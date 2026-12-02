<%@ WebHandler Language="C#" Class="KmaHubRelay" %>
// 기상 지도판 중계 (kgeodata.com/app/kmahub/relay.ashx)
// 하는 일: 브라우저 대신 기상청 API허브에 묻는다. 인증키는 이 폴더의 App_Data\kma.key 에서만 읽고 밖으로 내보내지 않는다.
// 지키는 것: (1) 아래 Routes 에 적은 주소·인자만 허용 (2) 응답을 저장해 두고 재사용 (3) 한 주소(IP)당 호출 횟수 제한
//            (4) 기상청으로 나가는 호출은 동시에 4개, 하루 15,000건까지.
// 주의: 서버의 기본 C# 컴파일러(5판)로 돌아가야 하므로 새 문법($"", ?., nameof 등)을 쓰지 않는다.
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web;

public class KmaHubRelay : IHttpHandler
{
    const string Upstream = "https://apihub.kma.go.kr/api";
    const int PerIpPerMinute = 120;
    const int DailyUpstreamBudget = 15000;
    const int UpstreamTimeoutMs = 45000;

    class Route
    {
        public string Path;                               // 기상청 주소 (Upstream 뒤)
        public Dictionary<string, string> Fixed;          // 늘 붙이는 값
        public Dictionary<string, Regex> Params;          // 받아 주는 인자와 모양 (모두 필수)
        public string YearParam;                          // 지난 해면 오래 저장
        public int TtlPastSec, TtlNowSec;
    }

    static readonly Dictionary<string, Route> Routes = BuildRoutes();
    static Dictionary<string, Route> BuildRoutes()
    {
        Regex year = new Regex("^(19|20)[0-9]{2}$"), num = new Regex("^[0-9]{1,3}$");
        Dictionary<string, Route> r = new Dictionary<string, Route>();
        // 한 해 태풍 목록 (지상기상연보)
        Route list = new Route();
        list.Path = "/typ02/openApi/SfcYearlyInfoService/getTyphoonList";
        list.Fixed = new Dictionary<string, string> { { "pageNo", "1" }, { "numOfRows", "100" }, { "dataType", "JSON" } };
        list.Params = new Dictionary<string, Regex> { { "year", year } };
        list.YearParam = "year"; list.TtlPastSec = 30 * 86400; list.TtlNowSec = 3600;
        r["typhoon/list"] = list;
        // 태풍 한 개의 경로(분석 + 최근 예측)
        Route track = new Route();
        track.Path = "/typ01/url/typ_data.php";
        track.Fixed = new Dictionary<string, string> { { "mode", "1" }, { "disp", "1" }, { "help", "2" } };
        track.Params = new Dictionary<string, Regex> { { "YY", year }, { "typ", num } };
        track.YearParam = "YY"; track.TtlPastSec = 90 * 86400; track.TtlNowSec = 1800;
        r["typhoon/track"] = track;
        return r;
    }

    class Entry { public string Text; public DateTime At; public bool Failed; }
    static readonly ConcurrentDictionary<string, Entry> Mem = new ConcurrentDictionary<string, Entry>();
    static readonly ConcurrentDictionary<string, int[]> Hits = new ConcurrentDictionary<string, int[]>();   // ip → {분, 횟수}
    static readonly ConcurrentDictionary<string, object> KeyLocks = new ConcurrentDictionary<string, object>();
    static readonly SemaphoreSlim Gate = new SemaphoreSlim(4);
    static int budgetDay = 0, budgetUsed = 0;
    static readonly object BudgetLock = new object();

    public bool IsReusable { get { return true; } }

    public void ProcessRequest(HttpContext ctx)
    {
        HttpResponse res = ctx.Response;
        res.TrySkipIisCustomErrors = true;
        res.Headers["X-Content-Type-Options"] = "nosniff";
        try
        {
            if (ctx.Request.HttpMethod != "GET") { Fail(res, 405, "GET 만 됩니다."); return; }
            string baseDir = Path.GetDirectoryName(ctx.Request.PhysicalPath);
            string name = ctx.Request.QueryString["name"] ?? "";

            if (name == "status")
            {
                res.ContentType = "application/json; charset=utf-8";
                res.Cache.SetCacheability(HttpCacheability.NoCache);
                res.Write("{\"key\":" + (ReadKey(baseDir).Length > 0 ? "true" : "false") + ",\"routes\":" + Routes.Count + "}");
                return;
            }

            Route route;
            if (!Routes.TryGetValue(name, out route)) { Fail(res, 404, "없는 자료 이름입니다."); return; }
            if (!AllowIp(ctx.Request.UserHostAddress ?? "?")) { res.Headers["Retry-After"] = "60"; Fail(res, 429, "요청이 너무 잦습니다. 1분 뒤 다시 시도해 주세요."); return; }

            // 허용한 인자만, 허용한 모양만
            List<KeyValuePair<string, string>> q = new List<KeyValuePair<string, string>>();
            foreach (KeyValuePair<string, string> kv in route.Fixed) q.Add(kv);
            foreach (KeyValuePair<string, Regex> kv in route.Params)
            {
                string v = ctx.Request.QueryString[kv.Key];
                if (string.IsNullOrEmpty(v) || !kv.Value.IsMatch(v)) { Fail(res, 400, kv.Key + " 값이 올바르지 않습니다."); return; }
                q.Add(new KeyValuePair<string, string>(kv.Key, v));
            }
            StringBuilder qs = new StringBuilder();
            foreach (KeyValuePair<string, string> kv in q) { if (qs.Length > 0) qs.Append('&'); qs.Append(kv.Key).Append('=').Append(Uri.EscapeDataString(kv.Value)); }

            int yearNow = DateTime.UtcNow.AddHours(9).Year, y;
            bool past = int.TryParse(ctx.Request.QueryString[route.YearParam], out y) && y < yearNow;
            int ttl = past ? route.TtlPastSec : route.TtlNowSec;

            string id = name + "?" + qs;
            string state;
            Entry e = Get(baseDir, id, route.Path + "?" + qs, ttl, out state);
            if (e == null || e.Failed) { Fail(res, 502, "기상청 서버가 응답하지 못했습니다. 잠시 뒤 다시 시도해 주세요."); return; }

            res.ContentType = "text/plain; charset=utf-8";
            res.Headers["X-Fetched-At"] = e.At.ToString("yyyy-MM-ddTHH:mm:ssZ");
            res.Headers["X-Cache"] = state;
            res.Cache.SetCacheability(HttpCacheability.Public);
            res.Cache.SetMaxAge(TimeSpan.FromSeconds(Math.Min(ttl, past ? 86400 : 300)));
            res.Write(e.Text);
        }
        catch (Exception)
        {
            Fail(res, 500, "중계 중 오류가 났습니다.");   // 자세한 내용(주소·키)은 밖으로 내보내지 않는다
        }
    }

    static void Fail(HttpResponse res, int status, string msg)
    {
        res.Clear();
        res.StatusCode = status;
        res.ContentType = "application/json; charset=utf-8";
        res.Cache.SetCacheability(HttpCacheability.NoCache);
        res.Write("{\"error\":\"" + msg.Replace("\\", "\\\\").Replace("\"", "\\\"") + "\"}");
    }

    static string ReadKey(string baseDir)
    {
        try { return File.ReadAllText(Path.Combine(baseDir, "App_Data", "kma.key")).Trim().Trim('﻿'); }
        catch { return ""; }
    }

    static bool AllowIp(string ip)
    {
        int minute = (int)(DateTime.UtcNow.Ticks / TimeSpan.TicksPerMinute);
        if (Hits.Count > 20000) Hits.Clear();
        int[] slot = Hits.GetOrAdd(ip, delegate(string k) { return new int[] { minute, 0 }; });
        lock (slot)
        {
            if (slot[0] != minute) { slot[0] = minute; slot[1] = 0; }
            slot[1]++;
            return slot[1] <= PerIpPerMinute;
        }
    }

    static bool TakeBudget()
    {
        lock (BudgetLock)
        {
            int day = (int)(DateTime.UtcNow.AddHours(9).Ticks / TimeSpan.TicksPerDay);
            if (day != budgetDay) { budgetDay = day; budgetUsed = 0; }
            if (budgetUsed >= DailyUpstreamBudget) return false;
            budgetUsed++;
            return true;
        }
    }

    static string CacheFile(string baseDir, string id)
    {
        using (SHA1 sha = SHA1.Create())
        {
            byte[] h = sha.ComputeHash(Encoding.UTF8.GetBytes(id));
            StringBuilder sb = new StringBuilder();
            foreach (byte b in h) sb.Append(b.ToString("x2"));
            return Path.Combine(baseDir, "App_Data", "cache", sb + ".txt");
        }
    }

    // 저장해 둔 것(메모리 → 파일)이 살아 있으면 그것을, 아니면 기상청에 묻는다. 같은 자료는 한 번에 한 요청만 나간다.
    static Entry Get(string baseDir, string id, string pathAndQuery, int ttl, out string state)
    {
        Entry e = Lookup(baseDir, id);
        if (e != null && !e.Failed && (DateTime.UtcNow - e.At).TotalSeconds < ttl) { state = "hit"; return e; }
        if (e != null && e.Failed && (DateTime.UtcNow - e.At).TotalSeconds < 60) { state = "fail-wait"; return Stale(baseDir, id, e); }

        object gate = KeyLocks.GetOrAdd(id, delegate(string k) { return new object(); });
        lock (gate)
        {
            e = Lookup(baseDir, id);
            if (e != null && !e.Failed && (DateTime.UtcNow - e.At).TotalSeconds < ttl) { state = "hit"; return e; }
            string text = Ask(baseDir, pathAndQuery);
            if (text != null)
            {
                Entry fresh = new Entry(); fresh.Text = text; fresh.At = DateTime.UtcNow;
                Mem[id] = fresh;
                try
                {
                    string f = CacheFile(baseDir, id);
                    Directory.CreateDirectory(Path.GetDirectoryName(f));
                    File.WriteAllText(f, text, new UTF8Encoding(false));
                }
                catch { }   // 파일에 못 적어도 메모리 저장으로 동작한다
                if (Mem.Count > 5000) Mem.Clear();
                state = "miss";
                return fresh;
            }
            // 실패: 1분 동안은 다시 묻지 않고, 낡은 것이라도 있으면 내준다
            Entry old = DiskOnly(baseDir, id);
            Entry failed = new Entry(); failed.Failed = true; failed.At = DateTime.UtcNow;
            Mem[id] = failed;
            state = old != null ? "stale" : "fail";
            return old ?? failed;
        }
    }

    static Entry Stale(string baseDir, string id, Entry failed) { return DiskOnly(baseDir, id) ?? failed; }

    static Entry Lookup(string baseDir, string id)
    {
        Entry e;
        if (Mem.TryGetValue(id, out e)) return e;
        e = DiskOnly(baseDir, id);
        if (e != null) Mem[id] = e;
        return e;
    }

    static Entry DiskOnly(string baseDir, string id)
    {
        try
        {
            string f = CacheFile(baseDir, id);
            if (!File.Exists(f)) return null;
            Entry e = new Entry(); e.Text = File.ReadAllText(f, Encoding.UTF8); e.At = File.GetLastWriteTimeUtc(f);
            return e;
        }
        catch { return null; }
    }

    // 기상청에 묻기. 실패하면 null. (키가 든 주소는 어디에도 적지 않는다)
    static string Ask(string baseDir, string pathAndQuery)
    {
        string key = ReadKey(baseDir);
        if (key.Length == 0) return null;
        if (!Gate.Wait(30000)) return null;
        try
        {
            for (int attempt = 0; attempt < 2; attempt++)
            {
                if (!TakeBudget()) return null;
                try
                {
                    ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
                    HttpWebRequest req = (HttpWebRequest)WebRequest.Create(Upstream + pathAndQuery + "&authKey=" + Uri.EscapeDataString(key));
                    req.Method = "GET"; req.Timeout = UpstreamTimeoutMs; req.ReadWriteTimeout = UpstreamTimeoutMs;
                    req.AllowAutoRedirect = false; req.UserAgent = "kmahub-relay";
                    using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                    using (Stream s = resp.GetResponseStream())
                    using (MemoryStream ms = new MemoryStream())
                    {
                        if (resp.StatusCode != HttpStatusCode.OK) continue;
                        byte[] buf = new byte[8192]; int n; long total = 0;
                        while ((n = s.Read(buf, 0, buf.Length)) > 0) { ms.Write(buf, 0, n); total += n; if (total > 8 * 1024 * 1024) return null; }
                        string text = Decode(ms.ToArray());
                        string head = text.Length > 200 ? text.Substring(0, 200) : text;
                        if (Regex.IsMatch(head, "^\\s*<(!DOCTYPE|html)", RegexOptions.IgnoreCase)) return null;   // 자료가 아니라 안내 화면
                        return text;
                    }
                }
                catch (WebException we)
                {
                    HttpWebResponse r = we.Response as HttpWebResponse;
                    if (r != null) { int code = (int)r.StatusCode; r.Close(); if (code == 401 || code == 403 || code == 404) return null; }
                    Thread.Sleep(1500);
                }
            }
            return null;
        }
        finally { Gate.Release(); }
    }

    // 기상청 글자 표는 EUC-KR, JSON 은 UTF-8. UTF-8 로 읽어 깨지면 EUC-KR 로 읽는다.
    static string Decode(byte[] bytes)
    {
        try { return new UTF8Encoding(false, true).GetString(bytes); }
        catch (DecoderFallbackException) { return Encoding.GetEncoding(51949).GetString(bytes); }
    }
}
