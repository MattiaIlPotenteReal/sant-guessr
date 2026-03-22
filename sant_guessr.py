"""
╔══════════════════════════════════════════════════════════════╗
║           SANT GUESSR  –  full santoria map                  ║
╚══════════════════════════════════════════════════════════════╝

Images folder structure:
  images/
    some_place/
      front.png  right.png  back.png  left.png  up.png  down.png
      coord.txt  <- "X Z"  or  "X Y Z"
    ...

Install:  pip install pygame pillow numpy requests
Run:      python sant_guessr.py
"""

import os, sys, math, random, threading, urllib.request, urllib.error, time

# ── frozen-exe / plain-script path helper ────────────────────────────────────
def _base_path():
    if getattr(sys, "frozen", False):
        return sys._MEIPASS                          # PyInstaller onefile temp dir
    return os.path.dirname(os.path.abspath(__file__))

BASE_DIR = _base_path()

# ── HTTP helper (requests → urllib fallback) ──────────────────────────────────
try:
    import requests as _req
    def _http_get_bytes(url, timeout=20):
        r = _req.get(url, timeout=timeout)
        return r.content if r.status_code == 200 else None
except ImportError:
    def _http_get_bytes(url, timeout=20):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                return r.read()
        except Exception:
            return None

import pygame
from PIL import Image

# ── config ────────────────────────────────────────────────────────────────────
WIN_W, WIN_H    = 1280, 720
IMAGES_DIR      = os.path.join(BASE_DIR, "images")
TILE_CACHE_DIR  = os.path.join(
    os.environ.get("APPDATA", os.path.expanduser("~/.local/share")),
    "santguessr", "tile_cache"
)
TILE_BASE_URL   = "https://atlas-map.santoria.net/tiles/minecraft_overworld/3"
TILE_MIN        = -10
TILE_MAX        =  10
TILE_PX         = 512
ROUNDS          = 5

MAP_N   = TILE_MAX - TILE_MIN + 1        # 21
MAP_PX  = MAP_N * TILE_PX                # 10752

# 1 map pixel = 1 Minecraft block
WORLD_OFFSET = -TILE_MIN * TILE_PX       # 5120  →  world(0,0) = pixel(5120,5120)

# Map display rect (square, centred)
MAP_MARGIN  = 60
MAP_DISP    = WIN_H - MAP_MARGIN * 2     # 600
MAP_SX      = (WIN_W - MAP_DISP) // 2   # 340
MAP_SY      = MAP_MARGIN                 # 60

# Colours
CB  = (12,  16,  14)
CP  = (22,  30,  24)
CA  = (88,  185, 84)
CA2 = (255, 204, 50)
CT  = (215, 230, 210)
CS  = (110, 140, 110)
CR  = (210, 55,  55)
CBR = (45,  60,  45)


# ── helpers ───────────────────────────────────────────────────────────────────
def fnt(size, bold=False):
    return pygame.font.SysFont("consolas,courier new,monospace", size, bold=bold)

def txt(surf, text, font, color, x, y, anchor="topleft"):
    s = font.render(text, True, color)
    surf.blit(s, s.get_rect(**{anchor: (x, y)}))

def world_to_map(bx, bz):
    return bx + WORLD_OFFSET, bz + WORLD_OFFSET

def map_to_world(px, py):
    return px - WORLD_OFFSET, py - WORLD_OFFSET

def parse_coord(path):
    try:
        nums = [float(p) for p in open(path).read().strip().split()
                if p.lstrip("-").replace(".", "").isdigit()]
        if len(nums) >= 3: return nums[0], nums[2]
        if len(nums) == 2: return nums[0], nums[1]
    except Exception as e:
        print(f"  [coord] {path}: {e}")
    return None


# ── location loader ───────────────────────────────────────────────────────────
FACE_NAMES = ["front", "right", "back", "left", "up", "down"]

def load_locations(images_dir):
    locs = []
    if not os.path.isdir(images_dir):
        print(f"[WARN] '{images_dir}' not found.")
        return locs
    for d in sorted(os.listdir(images_dir)):
        dpath = os.path.join(images_dir, d)
        if not os.path.isdir(dpath):
            continue
        faces = {}
        for name in FACE_NAMES:
            for ext in [".png", ".jpg", ".jpeg", ".bmp", ".webp"]:
                p = os.path.join(dpath, name + ext)
                if os.path.exists(p):
                    try:
                        pil = Image.open(p).convert("RGB")
                        if name == "up":
                            pil = pil.rotate(180).transpose(Image.FLIP_LEFT_RIGHT)
                        elif name == "down":
                            pil = pil.rotate(180).transpose(Image.FLIP_LEFT_RIGHT)
                        faces[name] = pil
                    except Exception as e:
                        print(f"  [load] {p}: {e}")
                    break
        if not faces:
            print(f"  [skip] {d}: no face images")
            continue
        coord = None
        cp = os.path.join(dpath, "coord.txt")
        if os.path.exists(cp):
            coord = parse_coord(cp)
            print(f"  [loc ] {d}  X={coord[0]:.0f} Z={coord[1]:.0f}" if coord
                  else f"  [loc ] {d}  (coord.txt unreadable)")
        else:
            print(f"  [loc ] {d}  (no coord.txt)")
        locs.append({"name": d, "faces": faces, "coord": coord})
    print(f"[INFO] {len(locs)} location(s) loaded.")
    return locs


# ── world map (download + assemble) ──────────────────────────────────────────
class WorldMap:
    TILE_MAX_AGE_DAYS = 3

    def __init__(self):
        self.surface    = None
        self.loading    = False
        self.downloading= False
        self.dl_done    = 0
        self.dl_total   = MAP_N * MAP_N
        self.dl_failed  = []
        self.progress   = 0
        self.total      = MAP_N * MAP_N
        self._lock      = threading.Lock()

    # ── tile expiry ───────────────────────────────────────────────────────────
    def _evict_old_tiles(self):
        if not os.path.isdir(TILE_CACHE_DIR):
            return
        cutoff = time.time() - self.TILE_MAX_AGE_DAYS * 86400
        removed = 0
        for f in os.listdir(TILE_CACHE_DIR):
            if not f.endswith(".png"):
                continue
            p = os.path.join(TILE_CACHE_DIR, f)
            try:
                if os.path.getmtime(p) < cutoff:
                    os.remove(p); removed += 1
            except Exception:
                pass
        if removed:
            print(f"[cache] evicted {removed} stale tile(s)")

    def all_cached(self):
        self._evict_old_tiles()
        for ty in range(TILE_MIN, TILE_MAX + 1):
            for tx in range(TILE_MIN, TILE_MAX + 1):
                if not os.path.exists(os.path.join(TILE_CACHE_DIR, f"{tx}_{ty}.png")):
                    return False
        return True

    # ── phase 1: download ─────────────────────────────────────────────────────
    def start_downloading(self):
        os.makedirs(TILE_CACHE_DIR, exist_ok=True)
        self.downloading = True
        self.dl_done = 0
        self.dl_failed = []
        threading.Thread(target=self._download_all, daemon=True).start()

    def _download_all(self):
        for ty in range(TILE_MIN, TILE_MAX + 1):
            for tx in range(TILE_MIN, TILE_MAX + 1):
                path = os.path.join(TILE_CACHE_DIR, f"{tx}_{ty}.png")
                if not os.path.exists(path):
                    data = _http_get_bytes(f"{TILE_BASE_URL}/{tx}_{ty}.png")
                    if data:
                        with open(path, "wb") as f: f.write(data)
                        print(f"  [dl] {tx}_{ty}.png")
                    else:
                        print(f"  [dl] FAIL {tx}_{ty}.png")
                        self.dl_failed.append((tx, ty))
                with self._lock:
                    self.dl_done += 1
        self.downloading = False

    # ── phase 2: blit into surface ────────────────────────────────────────────
    def start_loading(self):
        self.loading  = True
        self.progress = 0
        self.surface  = pygame.Surface((MAP_PX, MAP_PX))
        self.surface.fill((28, 38, 28))
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self):
        for ri, ty in enumerate(range(TILE_MIN, TILE_MAX + 1)):
            for ci, tx in enumerate(range(TILE_MIN, TILE_MAX + 1)):
                path = os.path.join(TILE_CACHE_DIR, f"{tx}_{ty}.png")
                tile = None
                if os.path.exists(path):
                    try:
                        img = pygame.image.load(path)
                        if img.get_width() != TILE_PX or img.get_height() != TILE_PX:
                            img = pygame.transform.smoothscale(img, (TILE_PX, TILE_PX))
                        tile = img.convert()
                    except Exception as e:
                        print(f"  [tile] load error {tx}_{ty}: {e}")
                px, py = ci * TILE_PX, ri * TILE_PX
                with self._lock:
                    if tile:
                        self.surface.blit(tile, (px, py))
                    else:
                        c = (35,50,35) if (ci+ri)%2==0 else (28,40,28)
                        self.surface.fill(c, (px, py, TILE_PX, TILE_PX))
                    self.progress += 1
        self.loading = False

    def get_scaled(self, size):
        if not self.surface: return None
        with self._lock:
            return pygame.transform.smoothscale(self.surface, size)


# ── cubemap 360 viewer ────────────────────────────────────────────────────────
class CubeView:
    RW, RH = 640, 360
    FOV    = 90.0
    _hud_icon        = None
    _hud_icon_loaded = False

    def __init__(self, faces: dict, name: str):
        import numpy as np
        self.name   = name
        self.yaw    = 0.0
        self.pitch  = 0.0
        self.zoom   = 1.0
        self._drag  = False
        self._dx = self._dy = 0
        self._yaw0 = self._pitch0 = 0.0
        self._dirty = True
        self._surf  = None
        self.face_np = {k: np.array(pil.convert("RGB"), dtype=np.uint8)
                        for k, pil in faces.items()}

    @classmethod
    def _get_hud_icon(cls):
        if not cls._hud_icon_loaded:
            cls._hud_icon_loaded = True
            p = os.path.join(BASE_DIR, "icon.ico")
            if os.path.exists(p):
                try:
                    img = pygame.image.load(p).convert_alpha()
                    cls._hud_icon = pygame.transform.smoothscale(img, (22, 22))
                except Exception:
                    pass
        return cls._hud_icon

    def handle_event(self, ev):
        if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
            self._drag = True
            self._dx, self._dy = ev.pos
            self._yaw0, self._pitch0 = self.yaw, self.pitch
        elif ev.type == pygame.MOUSEBUTTONUP and ev.button == 1:
            self._drag = False
        elif ev.type == pygame.MOUSEMOTION and self._drag:
            dx = ev.pos[0] - self._dx
            dy = ev.pos[1] - self._dy
            s  = 0.22 / self.zoom
            self.yaw   = (self._yaw0   + dx * s) % 360
            self.pitch = max(-89.0, min(89.0, self._pitch0 - dy * s))
            self._dirty = True
        elif ev.type == pygame.MOUSEWHEEL:
            self.zoom = max(0.5, min(3.5, self.zoom + ev.y * 0.12))
            self._dirty = True

    def render(self, dest):
        if self._dirty or self._surf is None:
            self._surf  = self._build()
            self._dirty = False
        pygame.transform.scale(self._surf, (WIN_W, WIN_H), dest)

    def _build(self):
        import numpy as np
        RW, RH = self.RW, self.RH
        th  = math.tan(math.radians(self.FOV / self.zoom) / 2)
        asp = WIN_W / WIN_H

        xs = (np.linspace(0, RW-1, RW) / (RW-1) * 2 - 1).astype(np.float32)
        ys = (np.linspace(0, RH-1, RH) / (RH-1) * 2 - 1).astype(np.float32)
        rx, ry_g = np.meshgrid(xs, ys)
        rx   =  rx.astype(np.float32)   * th * asp
        ry_g = -ry_g.astype(np.float32) * th
        rz   =  np.ones((RH, RW), np.float32)

        yr = math.radians(-self.yaw)
        cy, sy = math.cos(yr), math.sin(yr)
        x1 =  cy*rx + sy*rz
        z1 = -sy*rx + cy*rz
        y1 = ry_g

        pr = math.radians(self.pitch)
        cp, sp = math.cos(pr), math.sin(pr)
        x2 = x1
        y2 =  cp*y1 - sp*z1
        z2 =  sp*y1 + cp*z1

        mag = np.sqrt(x2**2 + y2**2 + z2**2)
        mag = np.where(mag == 0, 1e-10, mag)
        x2 /= mag; y2 /= mag; z2 /= mag

        out = np.zeros((RH, RW, 3), np.uint8)
        ax, ay, az = np.abs(x2), np.abs(y2), np.abs(z2)
        dom_x = (ax >= ay) & (ax >= az)
        dom_y = (ay >  ax) & (ay >= az)
        dom_z = (~dom_x) & (~dom_y)

        face_specs = [
            ("front", dom_z & (z2 >= 0),  x2/az,   y2/az),
            ("back",  dom_z & (z2 <  0), -x2/az,   y2/az),
            ("right", dom_x & (x2 >= 0), -z2/ax,   y2/ax),
            ("left",  dom_x & (x2 <  0),  z2/ax,   y2/ax),
            ("up",    dom_y & (y2 >= 0),  x2/ay,   z2/ay),
            ("down",  dom_y & (y2 <  0),  x2/ay,  -z2/ay),
        ]
        for face_name, mask, u_raw, v_raw in face_specs:
            if not mask.any(): continue
            arr = self.face_np.get(face_name)
            if arr is None:
                out[mask] = (180, 20, 180); continue
            H, W = arr.shape[:2]
            u = np.clip(((u_raw[mask]*0.5+0.5)*(W-1)).astype(np.int32), 0, W-1)
            v = np.clip(((0.5-v_raw[mask]*0.5)*(H-1)).astype(np.int32), 0, H-1)
            out[mask] = arr[v, u]

        return pygame.surfarray.make_surface(out.transpose(1, 0, 2))

    def draw_hud(self, surf, rnd, total, score):
        fb = fnt(17, bold=True)
        fs = fnt(13)
        ft = fnt(15, bold=True)

        # top bar
        bar = pygame.Surface((WIN_W, 36), pygame.SRCALPHA)
        bar.fill((0, 0, 0, 160))
        surf.blit(bar, (0, 0))

        icon = self._get_hud_icon()

        # Left: icon + ROUND x/y
        x_cursor = 10
        if icon:
            surf.blit(icon, (x_cursor, 7))
            x_cursor += 28
        txt(surf, f"ROUND {rnd}/{total}", fb, CA, x_cursor, 8)

        # Centre: icon + title
        title_surf = ft.render("Santoria GeoGuessr", True, CT)
        icon_gap   = 28 if icon else 0
        total_w    = icon_gap + title_surf.get_width()
        cx_start   = WIN_W // 2 - total_w // 2
        if icon:
            surf.blit(icon, (cx_start, 7))
        surf.blit(title_surf, (cx_start + icon_gap, 9))

        # Right: score
        txt(surf, f"Score: {score:,}", fb, CA2, WIN_W - 16, 8, anchor="topright")

        # bottom bar
        bot = pygame.Surface((WIN_W, 26), pygame.SRCALPHA)
        bot.fill((0, 0, 0, 140))
        surf.blit(bot, (0, WIN_H - 26))
        txt(surf, "Drag to look  ·  Scroll to zoom  ·  SPACE to open map",
            fs, CS, WIN_W//2, WIN_H - 18, anchor="midbottom")

        # compass
        cx, cy, r = WIN_W - 52, WIN_H - 62, 24
        pygame.draw.circle(surf, (0,0,0), (cx,cy), r+2)
        pygame.draw.circle(surf, CP,      (cx,cy), r)
        pygame.draw.circle(surf, CA,      (cx,cy), r, 2)
        a  = math.radians(-self.yaw)
        nx = cx + r*.7*math.sin(a)
        ny = cy - r*.7*math.cos(a)
        pygame.draw.line(surf, CR, (cx,cy), (int(nx),int(ny)), 3)
        pygame.draw.line(surf, CS, (cx,cy),
                         (int(cx-(nx-cx)*.5), int(cy-(ny-cy)*.5)), 2)
        txt(surf, "N", fnt(10,True), CA, cx, cy-r-2, anchor="midbottom")


# ── map overlay (zoomable / pannable) ────────────────────────────────────────
class MapOverlay:
    def __init__(self, wm: WorldMap):
        self.wm       = wm
        self.pin_map  = None
        self.view_cx  = MAP_PX / 2
        self.view_cy  = MAP_PX / 2
        self.zoom     = 1.0
        self.min_zoom = MAP_DISP / MAP_PX
        self.max_zoom = 8.0
        self._panning = False
        self._pan_sx = self._pan_sy = 0
        self._pan_cx0 = self._pan_cy0 = 0
        self._cache     = None
        self._cache_key = None

    def sc2map(self, sx, sy):
        return (self.view_cx + (sx - (MAP_SX + MAP_DISP/2)) / self.zoom,
                self.view_cy + (sy - (MAP_SY + MAP_DISP/2)) / self.zoom)

    def map2sc(self, mx, my):
        return (int((mx - self.view_cx) * self.zoom + MAP_SX + MAP_DISP/2),
                int((my - self.view_cy) * self.zoom + MAP_SY + MAP_DISP/2))

    def _clamp(self):
        hw = MAP_DISP / 2 / self.zoom
        self.view_cx = max(hw, min(MAP_PX - hw, self.view_cx))
        self.view_cy = max(hw, min(MAP_PX - hw, self.view_cy))

    def handle_event(self, ev):
        rect = pygame.Rect(MAP_SX, MAP_SY, MAP_DISP, MAP_DISP)
        if ev.type == pygame.MOUSEWHEEL and rect.collidepoint(pygame.mouse.get_pos()):
            mx_b, my_b = self.sc2map(*pygame.mouse.get_pos())
            self.zoom = max(self.min_zoom, min(self.max_zoom,
                           self.zoom * (1.15 if ev.y > 0 else 1/1.15)))
            sx, sy = pygame.mouse.get_pos()
            self.view_cx = mx_b - (sx - (MAP_SX + MAP_DISP/2)) / self.zoom
            self.view_cy = my_b - (sy - (MAP_SY + MAP_DISP/2)) / self.zoom
            self._clamp(); self._cache = None
        elif ev.type == pygame.MOUSEBUTTONDOWN:
            if ev.button == 1 and rect.collidepoint(ev.pos):
                self.pin_map = self.sc2map(*ev.pos)
            elif ev.button in (2, 3):
                self._panning = True
                self._pan_sx, self._pan_sy = ev.pos
                self._pan_cx0, self._pan_cy0 = self.view_cx, self.view_cy
        elif ev.type == pygame.MOUSEBUTTONUP and ev.button in (2, 3):
            self._panning = False
        elif ev.type == pygame.MOUSEMOTION and self._panning:
            dx = ev.pos[0] - self._pan_sx
            dy = ev.pos[1] - self._pan_sy
            self.view_cx = self._pan_cx0 - dx / self.zoom
            self.view_cy = self._pan_cy0 - dy / self.zoom
            self._clamp(); self._cache = None

    def _get_view(self):
        if not self.wm.surface: return None
        vis = MAP_DISP / self.zoom
        sx = max(0, min(MAP_PX-1, int(self.view_cx - vis/2)))
        sy = max(0, min(MAP_PX-1, int(self.view_cy - vis/2)))
        sw = max(1, min(MAP_PX-sx, int(vis)))
        sh = max(1, min(MAP_PX-sy, int(vis)))
        key = (sx, sy, sw, sh, self.wm.progress)
        if self._cache is not None and self._cache_key == key:
            return self._cache
        with self.wm._lock:
            region = self.wm.surface.subsurface(pygame.Rect(sx, sy, sw, sh))
            scaled = pygame.transform.scale(region, (MAP_DISP, MAP_DISP))
        self._cache = scaled; self._cache_key = key
        return scaled

    def draw(self, surf):
        ov = pygame.Surface((WIN_W, WIN_H), pygame.SRCALPHA)
        ov.fill((0,0,0,210)); surf.blit(ov, (0,0))

        view = self._get_view()
        if view:
            surf.blit(view, (MAP_SX, MAP_SY))
            self._draw_grid(surf)
        else:
            pygame.draw.rect(surf, (25,38,25), (MAP_SX,MAP_SY,MAP_DISP,MAP_DISP))
            pct = int(self.wm.progress*100/max(1,self.wm.total))
            txt(surf, f"Loading map … {pct}%", fnt(16,True), CT,
                WIN_W//2, MAP_SY+MAP_DISP//2, anchor="center")

        pygame.draw.rect(surf, CA, (MAP_SX,MAP_SY,MAP_DISP,MAP_DISP), 3, border_radius=4)

        surf.set_clip(pygame.Rect(MAP_SX, MAP_SY, MAP_DISP, MAP_DISP))
        if self.pin_map:
            self._draw_pin(surf, self.map2sc(*self.pin_map), CR, 11)
        surf.set_clip(None)

        fb, fs = fnt(15,True), fnt(13)
        txt(surf, "WHERE IN THE WORLD IS THIS?", fb, CA,
            WIN_W//2, MAP_SY-30, anchor="midbottom")

        mx, my = pygame.mouse.get_pos()
        if pygame.Rect(MAP_SX,MAP_SY,MAP_DISP,MAP_DISP).collidepoint(mx,my):
            cx, cz = map_to_world(*self.sc2map(mx,my))
            txt(surf, f"X={cx:.0f}  Z={cz:.0f}", fnt(12), CS,
                MAP_SX+MAP_DISP-4, MAP_SY+4, anchor="topright")

        zoom_pct = int(self.zoom / self.min_zoom * 100)
        txt(surf, f"Zoom: {zoom_pct}%  (scroll to zoom, right-drag to pan)",
            fnt(11), CS, MAP_SX, MAP_SY+MAP_DISP+4, anchor="topleft")

        if self.pin_map:
            bx, bz = map_to_world(*self.pin_map)
            txt(surf, f"Pin: X={bx:.0f}  Z={bz:.0f}", fs, CT,
                WIN_W//2, MAP_SY+MAP_DISP+4, anchor="midtop")
            txt(surf, "ENTER → confirm   ESC → back to view", fs, CS,
                WIN_W//2, MAP_SY+MAP_DISP+24, anchor="midtop")
        else:
            txt(surf, "Click the map to drop your pin", fs, CS,
                WIN_W//2, MAP_SY+MAP_DISP+4, anchor="midtop")

    def _draw_grid(self, surf):
        ft   = fnt(10)
        step = 1000
        vis  = MAP_DISP / self.zoom
        lw = int(self.view_cx - vis/2 - WORLD_OFFSET)
        rw = int(self.view_cx + vis/2 - WORLD_OFFSET)
        tw = int(self.view_cy - vis/2 - WORLD_OFFSET)
        bw = int(self.view_cy + vis/2 - WORLD_OFFSET)
        for wx in range((lw//step)*step, rw+step, step):
            sx, _ = self.map2sc(wx+WORLD_OFFSET, 0)
            if MAP_SX <= sx <= MAP_SX+MAP_DISP:
                pygame.draw.line(surf,(55,75,55),(sx,MAP_SY),(sx,MAP_SY+MAP_DISP))
                txt(surf, str(wx), ft, CS, sx, MAP_SY+2, anchor="midtop")
        for wz in range((tw//step)*step, bw+step, step):
            _, sy = self.map2sc(0, wz+WORLD_OFFSET)
            if MAP_SY <= sy <= MAP_SY+MAP_DISP:
                pygame.draw.line(surf,(55,75,55),(MAP_SX,sy),(MAP_SX+MAP_DISP,sy))
                txt(surf, str(wz), ft, CS, MAP_SX+2, sy, anchor="midleft")

    def _draw_pin(self, surf, pos, color, size):
        px, py = pos
        pygame.draw.circle(surf, (0,0,0),      (px+2,py+2), size)
        pygame.draw.circle(surf, color,         (px,py),     size)
        pygame.draw.circle(surf, (255,255,255), (px,py),     size, 2)
        pygame.draw.polygon(surf, color,
                            [(px-3,py+size),(px+3,py+size),(px,py+size+9)])


# ── result screen ─────────────────────────────────────────────────────────────
class ResultScreen:
    def __init__(self, wm, guess_map, answer_map, score, has_coord, rnd, total):
        self.wm        = wm
        self.guess     = guess_map
        self.answer    = answer_map
        self.score     = score
        self.has_coord = has_coord
        self.rnd       = rnd
        self.total     = total
        self._scaled   = wm.get_scaled((MAP_DISP, MAP_DISP)) if wm.surface else None

    def m2s(self, mx, my):
        return (int(mx*MAP_DISP/MAP_PX+MAP_SX), int(my*MAP_DISP/MAP_PX+MAP_SY))

    def draw(self, surf):
        surf.fill(CB)
        if self._scaled:
            surf.blit(self._scaled, (MAP_SX, MAP_SY))
        pygame.draw.rect(surf, CA, (MAP_SX,MAP_SY,MAP_DISP,MAP_DISP), 3, border_radius=4)

        gs  = self.m2s(*self.guess)
        ans = self.m2s(*self.answer)
        pygame.draw.line(surf, CA2, gs, ans, 2)
        self._pin(surf, ans, CA, "✓ ANSWER",   13)
        self._pin(surf, gs,  CR, "YOUR GUESS", 10)

        pygame.draw.rect(surf, CP, (0, 0, WIN_W, MAP_SY-4))
        txt(surf, f"ROUND {self.rnd}/{self.total}",
            fnt(16,True), CS, WIN_W//2, 4, anchor="midtop")
        txt(surf, f"{self.score:,}  pts",
            fnt(28,True), CA2, WIN_W//2, 24, anchor="midtop")

        dist = math.hypot(self.guess[0]-self.answer[0], self.guess[1]-self.answer[1])
        if self.has_coord:
            gx,gz = map_to_world(*self.guess)
            ax,az = map_to_world(*self.answer)
            txt(surf, f"Real location:  X = {ax:.0f}   Z = {az:.0f}",
                fnt(15,True), CA, WIN_W//2, 60, anchor="midtop")
            txt(surf, f"Your guess:     X = {gx:.0f}   Z = {gz:.0f}",
                fnt(14), CT, WIN_W//2, 82, anchor="midtop")
            txt(surf, f"Distance:  {dist:,.0f} blocks",
                fnt(16,True), CA2, WIN_W//2, 106, anchor="midtop")
        else:
            txt(surf, f"Distance:  {dist:,.0f} blocks  (no coord.txt — random position)",
                fnt(14), CS, WIN_W//2, 68, anchor="midtop")

        txt(surf, "SPACE / ENTER → next round",
            fnt(13), CS, WIN_W//2, WIN_H-18, anchor="midbottom")

    def _pin(self, surf, pos, color, label, size):
        px, py = pos
        pygame.draw.circle(surf, (0,0,0),      (px+2,py+2), size)
        pygame.draw.circle(surf, color,         (px,py),     size)
        pygame.draw.circle(surf, (255,255,255), (px,py),     size, 2)
        pygame.draw.polygon(surf, color,
                            [(px-3,py+size),(px+3,py+size),(px,py+size+9)])
        txt(surf, label, fnt(11,True), (255,255,255), px, py-size-2, anchor="midbottom")

    def handle_event(self, ev):
        if ev.type == pygame.KEYDOWN and ev.key in (pygame.K_SPACE, pygame.K_RETURN):
            return "next"


# ── final screen ──────────────────────────────────────────────────────────────
class FinalScreen:
    def __init__(self, total, rounds_list):
        self.total  = total
        self.rounds = rounds_list
        self.max    = 5000 * ROUNDS

    def draw(self, surf):
        surf.fill(CB)
        pct = self.total * 100 / max(1, self.max)
        if   pct >= 85: rank, rc = "MASTER EXPLORER",  CA
        elif pct >= 65: rank, rc = "SKILLED NAVIGATOR", CA2
        elif pct >= 40: rank, rc = "CASUAL WANDERER",   CT
        else:           rank, rc = "LOST PILGRIM",      CS
        txt(surf, "SANTORIA GEOGUESSR", fnt(48,True), CA,  WIN_W//2, 50,  anchor="midtop")
        txt(surf, f"{self.total:,} / {self.max:,} pts", fnt(30,True), CA2, WIN_W//2, 120, anchor="midtop")
        txt(surf, rank, fnt(20), rc, WIN_W//2, 168, anchor="midtop")
        for i, (rn, sc) in enumerate(self.rounds):
            bw = int(380*sc/5000)
            bx = WIN_W//2-190
            by = 220+i*42
            pygame.draw.rect(surf, CP, (bx,by+14,380,18), border_radius=5)
            if bw: pygame.draw.rect(surf, CA, (bx,by+14,bw,18), border_radius=5)
            txt(surf, f"Round {rn}", fnt(14), CS,  bx-8,   by+14, anchor="topright")
            txt(surf, f"{sc:,} pts", fnt(14), CA2, bx+390, by+14, anchor="topleft")
        txt(surf, "ENTER → play again     ESC → quit",
            fnt(14), CS, WIN_W//2, WIN_H-24, anchor="midbottom")

    def handle_event(self, ev):
        if ev.type == pygame.KEYDOWN:
            if ev.key in (pygame.K_SPACE, pygame.K_RETURN): return "restart"
            if ev.key == pygame.K_ESCAPE:                   return "quit"


# ── loading / downloading screens ────────────────────────────────────────────
def _pbar(surf, x, y, w, h, pct, color=None):
    color = color or CA
    pygame.draw.rect(surf, CP,  (x,y,w,h), border_radius=6)
    if pct > 0:
        pygame.draw.rect(surf, color, (x,y,int(w*pct/100),h), border_radius=6)
    pygame.draw.rect(surf, CBR, (x,y,w,h), 2, border_radius=6)

def draw_downloading(surf, wm, n_locs):
    surf.fill(CB)
    txt(surf, "SANTORIA GEOGUESSR", fnt(44,True), CA, WIN_W//2, 70, anchor="midtop")
    txt(surf, "Downloading map tiles…", fnt(22), CT, WIN_W//2, 140, anchor="midtop")
    with wm._lock:
        done  = wm.dl_done
        fails = len(wm.dl_failed)
    pct = int(done*100/max(1,wm.dl_total))
    bw,bx,by = 560,(WIN_W-560)//2,184
    _pbar(surf,bx,by,bw,28,pct)
    txt(surf, f"{done} / {wm.dl_total}  ({pct}%)", fnt(14), CT, WIN_W//2, by+14, anchor="center")
    if fails:
        txt(surf, f"⚠  {fails} tile(s) failed (check connection)",
            fnt(13), CA2, WIN_W//2, by+40, anchor="midtop")
    txt(surf, "This only happens once — tiles are cached for 3 days.",
        fnt(13), CS, WIN_W//2, by+70, anchor="midtop")
    if n_locs:
        txt(surf, f"✓  {n_locs} location(s) ready", fnt(13), CA, WIN_W//2, by+100, anchor="midtop")

def draw_loading(surf, wm, n_locs):
    surf.fill(CB)
    txt(surf, "SANTORIA GEOGUESSR", fnt(44,True), CA, WIN_W//2, 70, anchor="midtop")
    txt(surf, "Building map…", fnt(22), CT, WIN_W//2, 140, anchor="midtop")
    pct = int(wm.progress*100/max(1,wm.total))
    bw,bx,by = 560,(WIN_W-560)//2,184
    _pbar(surf,bx,by,bw,28,pct)
    txt(surf, f"{wm.progress} / {wm.total}  ({pct}%)", fnt(14), CT, WIN_W//2, by+14, anchor="center")
    if n_locs:
        txt(surf, f"✓  {n_locs} location(s) ready", fnt(13), CA, WIN_W//2, by+48, anchor="midtop")
    else:
        txt(surf, f"⚠  No locations in '{IMAGES_DIR}'", fnt(13), CR, WIN_W//2, by+48, anchor="midtop")


# ── scoring ───────────────────────────────────────────────────────────────────
def calc_score(guess, answer):
    dist  = math.hypot(guess[0]-answer[0], guess[1]-answer[1])
    r     = max(0.0, 1.0 - dist / (MAP_PX * 0.75))
    return int(5000 * r**1.8)


# ── demo fallback ─────────────────────────────────────────────────────────────
def make_demo_locations():
    from PIL import ImageDraw
    colours = {"front":(80,120,80),"right":(70,100,140),"back":(140,90,70),
               "left":(130,120,50),"up":(100,140,170),"down":(90,70,50)}
    demos = []
    for i in range(5):
        faces = {}
        for name, base in colours.items():
            c   = tuple(min(255, v+i*18) for v in base)
            pil = Image.new("RGB", (1024,1024), c)
            ImageDraw.Draw(pil).text((20,490),
                f"Demo {i+1} – {name.upper()}  (add images to '{IMAGES_DIR}')",
                fill=(255,255,255))
            faces[name] = pil
        demos.append({"name":f"Demo_{i+1}","faces":faces,"coord":None})
    return demos


# ── main game ─────────────────────────────────────────────────────────────────
class Game:
    def __init__(self):
        pygame.init()

        # Set icon BEFORE set_mode → applies to window title bar and taskbar
        # We load via Pillow first so multi-size .ico files are handled correctly,
        # then convert to a 32×32 pygame surface (the size Windows expects).
        _icon_path = os.path.join(BASE_DIR, "icon.ico")
        if os.path.exists(_icon_path):
            try:
                _pil_icon = Image.open(_icon_path).convert("RGBA").resize((32, 32), Image.LANCZOS)
                _icon_data = _pil_icon.tobytes()
                _icon_surf = pygame.image.fromstring(_icon_data, (32, 32), "RGBA")
                pygame.display.set_icon(_icon_surf)
            except Exception as e:
                print(f"[icon] {e}")

        self.screen = pygame.display.set_mode((WIN_W, WIN_H))
        pygame.display.set_caption("Santoria GeoGuessr")
        self.clock  = pygame.time.Clock()

        self.wm = WorldMap()
        if self.wm.all_cached():
            self.state = "loading"
            self.wm.start_loading()
        else:
            self.state = "downloading"
            self.wm.start_downloading()

        self.all_locs = load_locations(IMAGES_DIR) or make_demo_locations()

        for loc in self.all_locs:
            loc["answer_px"] = (world_to_map(*loc["coord"]) if loc["coord"]
                                else (random.randint(0,MAP_PX-1), random.randint(0,MAP_PX-1)))

        self.round_locs   = []
        self.round_idx    = 0
        self.view = self.map_ov = self.result = self.final = None
        self.round_scores = []
        self.total_score  = 0

    def start_game(self):
        pool = self.all_locs * (ROUNDS // len(self.all_locs) + 1)
        self.round_locs   = random.sample(pool, ROUNDS)
        self.round_idx    = 0
        self.round_scores = []
        self.total_score  = 0
        self._start_round()

    def _start_round(self):
        loc         = self.round_locs[self.round_idx]
        self.view   = CubeView(loc["faces"], loc["name"])
        self.map_ov = MapOverlay(self.wm)
        self.state  = "view"

    def _submit(self):
        guess  = self.map_ov.pin_map
        loc    = self.round_locs[self.round_idx]
        sc     = calc_score(guess, loc["answer_px"])
        self.total_score += sc
        self.round_scores.append((self.round_idx+1, sc))
        self.result = ResultScreen(self.wm, guess, loc["answer_px"], sc,
                                   loc["coord"] is not None,
                                   self.round_idx+1, ROUNDS)
        self.state = "result"

    def _next_round(self):
        self.round_idx += 1
        if self.round_idx >= ROUNDS:
            self.final = FinalScreen(self.total_score, self.round_scores)
            self.state = "final"
        else:
            self._start_round()

    def run(self):
        running = True
        while running:
            self.clock.tick(60)
            for ev in pygame.event.get():
                if ev.type == pygame.QUIT:
                    running = False
                elif self.state == "view":
                    self.view.handle_event(ev)
                    if ev.type == pygame.KEYDOWN:
                        if   ev.key == pygame.K_SPACE:  self.state = "map"
                        elif ev.key == pygame.K_ESCAPE: running = False
                elif self.state == "map":
                    self.map_ov.handle_event(ev)
                    if ev.type == pygame.KEYDOWN:
                        if ev.key == pygame.K_ESCAPE:   self.state = "view"
                        elif ev.key in (pygame.K_RETURN, pygame.K_g):
                            if self.map_ov.pin_map:     self._submit()
                elif self.state == "result":
                    if self.result.handle_event(ev) == "next": self._next_round()
                elif self.state == "final":
                    a = self.final.handle_event(ev)
                    if   a == "restart": self.start_game()
                    elif a == "quit":    running = False

            self.screen.fill(CB)
            n = sum(1 for l in self.all_locs if "Demo" not in l["name"])
            if self.state == "downloading":
                if not self.wm.downloading:
                    self.state = "loading"; self.wm.start_loading()
                else:
                    draw_downloading(self.screen, self.wm, n)
            elif self.state == "loading":
                if not self.wm.loading: self.start_game()
                else:                   draw_loading(self.screen, self.wm, n)
            elif self.state == "view":
                self.view.render(self.screen)
                self.view.draw_hud(self.screen, self.round_idx+1, ROUNDS, self.total_score)
            elif self.state == "map":
                self.view.render(self.screen)
                self.map_ov.draw(self.screen)
            elif self.state == "result":
                self.result.draw(self.screen)
            elif self.state == "final":
                self.final.draw(self.screen)
            pygame.display.flip()

        pygame.quit()


if __name__ == "__main__":
    try:
        import numpy as np
    except ImportError:
        print("numpy required:  pip install pygame pillow numpy requests")
        sys.exit(1)
    Game().run()
