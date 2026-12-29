"""
GLB(텍스처 메시) -> thumb.jpg  (LAS + GLB 로 올린 기록의 대표 그림: 스캔 안에서 가장 잘 보이는 장면을 골라 그린다)

  python -I thumb_glb.py --glb <mesh.glb> --out <thumb.jpg> [--size 640]

Scaniverse·Polycam 내보내기에는 사진(rgb.mp4)이 없어 thumbnail.py 를 쓸 수 없다. 여기서는 눈높이 자리 여러 곳에서
둘러본 작은 그림을 광선 투사로 그려 보고 (구멍이 적고, 코앞 벽이 아니고, 볼 것이 많은 방향) 가장 좋은 하나를 크게 그린다.
방이 아닌 작은 물체·바깥 스캔은 안쪽 자리가 마땅치 않으므로 비스듬히 위에서 본 장면도 후보에 넣는다.
실패하면 0 이 아닌 코드로 끝난다 (썸네일은 선택 사항 — 부르는 쪽은 계속 진행).
"""
import argparse
import os
import sys
import time

import numpy as np


def load(path):
    """-> (정점, 면, uv, 텍스처 HxWx3 uint8) 목록"""
    import trimesh
    out = []
    for m in trimesh.load(path, force="scene").dump():
        if not isinstance(m, trimesh.Trimesh) or not len(m.faces):
            continue
        mat = getattr(m.visual, "material", None)
        img = getattr(mat, "baseColorTexture", None) or getattr(mat, "image", None)
        uv = getattr(m.visual, "uv", None)
        if img is not None and uv is not None:
            tex = np.asarray(img.convert("RGB"))
        else:                                              # 텍스처가 없으면 정점 색을 1줄짜리 그림처럼 쓴다
            tex, uv = None, None
        vc = None if tex is not None else np.asarray(m.visual.to_color().vertex_colors)[:, :3]
        out.append((np.asarray(m.vertices, np.float32), np.asarray(m.faces, np.uint32), None if uv is None else np.asarray(uv), tex, vc))
    if not out:
        raise SystemExit("메시가 없습니다")
    return out


class View:
    def __init__(self, parts):
        import open3d as o3d
        self.o3d, self.parts = o3d, parts
        self.scene = o3d.t.geometry.RaycastingScene()
        for p in parts:
            self.scene.add_triangles(o3d.core.Tensor(p[0]), o3d.core.Tensor(p[1]))

    def render(self, eye, fwd, w, h, tan_x, ss=1):
        """-> (그림 HxWx3 float 0..255, 맞은 곳, 거리)"""
        w2, h2 = w * ss, h * ss
        f = np.asarray(fwd, float) / np.linalg.norm(fwd)
        r = np.cross(f, [0, 1, 0])
        r /= np.linalg.norm(r)
        up = np.cross(r, f)
        u, v = np.meshgrid(np.linspace(-tan_x, tan_x, w2), np.linspace(tan_x * h / w, -tan_x * h / w, h2))
        d = f + u[..., None] * r + v[..., None] * up
        q = self.scene.cast_rays(self.o3d.core.Tensor(np.concatenate([np.broadcast_to(eye, d.shape), d], -1).astype(np.float32)))
        t, geo, tri, b = (q[k].numpy() for k in ("t_hit", "geometry_ids", "primitive_ids", "primitive_uvs"))
        hit = np.isfinite(t)
        img = np.full((h2, w2, 3), 28.0, np.float32)
        for i, (V, F, uv, tex, vc) in enumerate(self.parts):
            ok = hit & (geo == i)
            if not ok.any():
                continue
            face, bb = F[tri[ok]], b[ok]
            k = np.stack([1 - bb.sum(-1), bb[:, 0], bb[:, 1]], -1)
            if tex is not None:
                p = np.einsum("ij,ijk->ik", k, uv[face])
                th, tw = tex.shape[:2]
                img[ok] = tex[np.clip((1 - p[:, 1] % 1) * th, 0, th - 1).astype(int), np.clip((p[:, 0] % 1) * tw, 0, tw - 1).astype(int)]
            else:
                img[ok] = np.einsum("ij,ijk->ik", k, vc[face].astype(np.float32))
        if ss > 1:
            img = img.reshape(h, ss, w, ss, 3).mean((1, 3))
        return img, hit, t


def score(img, hit, t):
    """클수록 좋다: 채워진 정도가 먼저, 그다음 알맞은 거리·볼 것(무늬)·밝기"""
    if hit.mean() < 0.3:
        return -1.0
    near = float((t[hit] < 0.7).mean())
    g = img.mean(-1)
    detail = float(np.abs(np.diff(g, axis=0)).mean() + np.abs(np.diff(g, axis=1)).mean())
    depth = float(np.clip(np.median(t[hit]) / 4.0, 0, 1))
    dark = float((g < 40).mean())
    return 3.0 * min(float(hit.mean()), 0.96) ** 2 - 1.5 * near + 1.2 * depth + 0.09 * min(detail, 16.0) - 0.8 * dark


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--glb", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--size", type=int, default=640)
    a = ap.parse_args()
    from PIL import Image
    t0 = time.time()
    parts = load(a.glb)
    V = np.concatenate([p[0] for p in parts])
    lo, hi = np.percentile(V, 1, axis=0), np.percentile(V, 99, axis=0)
    size, c = hi - lo, (lo + hi) / 2
    view = View(parts)
    cand = []
    if min(size[0], size[2]) > 1.8 and size[1] > 1.5:       # 방: 바닥 위 1.5 m, 3x3 자리에서 30도마다
        import open3d as o3d
        eyes = [np.array([c[0] + i * size[0] * 0.27, lo[1] + min(1.5, size[1] * 0.6), c[2] + j * size[2] * 0.27])
                for i in (-1, 0, 1) for j in (-1, 0, 1)]
        gap = view.scene.compute_distance(o3d.core.Tensor(np.array(eyes, np.float32))).numpy()
        for e, dist in zip(eyes, gap):
            if dist < 0.25:                                  # 가구·벽 속
                continue
            for yaw in np.radians(np.arange(0, 360, 30)):
                cand.append((e, np.array([np.sin(yaw), -0.16, np.cos(yaw)]), 0.95))
    rad = float(np.linalg.norm(size)) / 2                    # 바깥에서 비스듬히 (물체·건물 겉)
    for yaw in np.radians(np.arange(20, 380, 60)):
        d = np.array([np.sin(yaw), 0.75, np.cos(yaw)])
        d /= np.linalg.norm(d)
        cand.append((c + d * rad * 2.2, -d, 0.55))
    best = max(cand, key=lambda k: score(*view.render(k[0], k[1], 96, 72, k[2])))
    w, h = a.size, a.size * 3 // 4
    img, hit, _ = view.render(best[0], best[1], w, h, best[2], ss=2)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)).save(a.out, "JPEG", quality=86)
    print(f"thumb: {w}x{h}, 후보 {len(cand)}개, 채움 {hit.mean() * 100:.0f} %, {time.time() - t0:.1f}s -> {a.out}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
