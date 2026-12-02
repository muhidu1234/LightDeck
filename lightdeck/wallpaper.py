"""Wallpaper colors: pick the main colors of what's on your desktop, for the lights.

Where the colors come from (SOURCES):
  "Screen"             what the main screen shows right now (animated wallpapers, apps, games); LightDeck's
                       own window is left out. Checked every few seconds. Nothing is saved to disk.
  "Wallpaper Engine"   the preview picture of the wallpaper Wallpaper Engine shows (works behind windows)
  "Windows wallpaper"  the normal Windows desktop picture

signature(source)  cheap check to notice a new wallpaper (None for "Screen": it is simply checked again)
load(source)       the picture as a small Pillow image, or None (with a reason in last_problem)
extract()          the picture's main colors, most important first, tuned for real LEDs
"""
import colorsys
import ctypes
import json
import os
import re
import winreg
from ctypes import wintypes
from pathlib import Path

from PIL import Image

SPI_GETDESKWALLPAPER = 0x0073
# Windows keeps a copy of the current picture here (also for slideshows and some Spotlight pictures)
TRANSCODED = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Themes" / "TranscodedWallpaper"
ROLES = ("All colors", "Main color", "Accents")    # how a light uses the wallpaper colors
SOURCES = ("Screen", "Wallpaper Engine", "Windows wallpaper")
SOURCE_HINTS = {
    "Screen": "what your main screen shows, every few seconds: animated wallpapers, apps and games too",
    "Wallpaper Engine": "the wallpaper Wallpaper Engine is showing, even with windows over it",
    "Windows wallpaper": "the normal Windows desktop picture",
}
last_problem = ""      # why the last load() gave nothing (shown in the app)


# ---------- Windows wallpaper ----------
def wallpaper_path():
    """Path of the desktop picture, or None (plain color desktop)."""
    try:
        buf = ctypes.create_unicode_buffer(520)
        if ctypes.windll.user32.SystemParametersInfoW(SPI_GETDESKWALLPAPER, len(buf), buf, 0):
            p = Path(buf.value)
            if buf.value and p.is_file():
                return p
    except Exception:
        pass
    return TRANSCODED if TRANSCODED.is_file() else None


def desktop_color():
    """The plain desktop color (used when there is no picture)."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Colors") as k:
            r, g, b = (int(v) for v in winreg.QueryValueEx(k, "Background")[0].split()[:3])
            return (r, g, b)
    except Exception:
        return (0, 60, 255)


def _file_sig(p):
    try:
        st = Path(p).stat()
        return f"{p}|{int(st.st_mtime)}|{st.st_size}"
    except Exception:
        return str(p)


# ---------- Wallpaper Engine ----------
def _steam_libraries():
    roots = []
    for hive, key in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")):
        try:
            with winreg.OpenKey(hive, key) as k:
                for name in ("SteamPath", "InstallPath"):
                    try:
                        roots.append(Path(winreg.QueryValueEx(k, name)[0]))
                    except OSError:
                        pass
        except OSError:
            pass
    libs = []
    for r in roots:
        libs.append(r)
        try:      # other Steam library folders (e.g. on another drive)
            vdf = (r / "steamapps" / "libraryfolders.vdf").read_text(encoding="utf-8", errors="ignore")
            libs += [Path(m.replace("\\\\", "\\")) for m in re.findall(r'"path"\s+"([^"]+)"', vdf)]
        except OSError:
            pass
    out = []
    for p in libs:
        if p not in out:
            out.append(p)
    return out


def we_config():
    """Path of Wallpaper Engine's config.json, or None if it isn't installed."""
    for lib in _steam_libraries():
        p = lib / "steamapps" / "common" / "wallpaper_engine" / "config.json"
        if p.is_file():
            return p
    return None


def we_wallpaper():
    """(project folder, picture of it) of the wallpaper Wallpaper Engine shows on the main monitor, or None."""
    cfg = we_config()
    if cfg is None:
        return None
    data = json.loads(cfg.read_text(encoding="utf-8-sig"))
    users = [v for v in data.values() if isinstance(v, dict) and "general" in v]
    me = data.get(os.environ.get("USERNAME", ""))
    if isinstance(me, dict) and "general" in me:
        users = [me] + users
    for u in users:
        sel = (u["general"].get("wallpaperconfig") or {}).get("selectedwallpapers") or {}
        mons = sorted(sel.items(), key=lambda kv: (kv[0] != "Monitor0", kv[0]))     # main monitor first
        for _, m in mons:
            f = Path(str((m or {}).get("file") or ""))
            folder = f.parent if f.suffix else f
            if not folder.is_dir():
                continue
            pic = None
            try:
                proj = json.loads((folder / "project.json").read_text(encoding="utf-8-sig"))
                if proj.get("preview"):
                    pic = folder / proj["preview"]
            except Exception:
                pass
            if pic is None or not pic.is_file():
                pic = next((p for p in folder.glob("preview.*") if p.is_file()), None)
            if pic is None and f.suffix.lower() in (".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp"):
                pic = f
            if pic is not None:
                return folder, pic
    return None


# ---------- the screen ----------
WDA_NONE, WDA_EXCLUDEFROMCAPTURE = 0x00, 0x11


def _own_windows():
    """[(handle, (left, top, right, bottom))] of LightDeck's own visible windows."""
    user32 = ctypes.windll.user32
    pid, found = os.getpid(), []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
            r = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(r)):
                found.append((hwnd, (r.left, r.top, r.right, r.bottom)))
        return True
    user32.EnumWindows(proc(each), 0)
    return found


def is_blank(img):
    """True for a (nearly) all-black picture: the screen while a game loads, the PC wakes up or is locked."""
    small = img.convert("L").resize((64, 36))
    hist = small.histogram()
    return sum(hist[:14]) >= 0.997 * sum(hist)


def grab_screen(max_size=480):
    """The main screen as a small picture, as if LightDeck's own windows weren't there.

    For the ~50 ms of the picture, LightDeck's windows are marked "leave me out of screen captures"
    (Windows 10 2004 and newer), so the picture shows what is behind them; then the mark is removed
    again, so your own screenshots and recordings still see LightDeck. Older Windows: the windows
    are painted black instead (and if they cover nearly all of the screen, there is nothing to read)."""
    global last_problem
    import time
    from PIL import ImageDraw, ImageGrab
    user32 = ctypes.windll.user32
    own = _own_windows()
    hidden_ok = []
    for hwnd, _ in own:
        if user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
            hidden_ok.append(hwnd)
    try:
        if hidden_ok:
            time.sleep(0.06)                          # let Windows redraw the screen without them
        shot = ImageGrab.grab()                       # main monitor only
    finally:
        for hwnd in hidden_ok:
            user32.SetWindowDisplayAffinity(hwnd, WDA_NONE)
    w, h = shot.size
    covered = 0
    d = ImageDraw.Draw(shot)
    for hwnd, (l, t, r, b) in own:
        if hwnd in hidden_ok:
            continue
        l, t, r, b = max(0, l), max(0, t), min(w, r), min(h, b)
        if r > l and b > t:
            d.rectangle((l, t, r - 1, b - 1), fill=(0, 0, 0))
            covered += (r - l) * (b - t)
    if covered > 0.85 * w * h:
        last_problem = "LightDeck's window covers the screen: minimize it or move it aside to read the screen."
        return None
    shot.thumbnail((max_size, max_size))
    return shot


# ---------- one way in for the app ----------
def signature(source="Windows wallpaper"):
    """Changes whenever the wallpaper changes (cheap: no picture is opened). None for "Screen"."""
    if source == "Screen":
        return None
    if source == "Wallpaper Engine":
        cfg = we_config()
        try:
            got = we_wallpaper()
        except Exception:
            got = None
        return "WE " + _file_sig(cfg) + " ; " + (_file_sig(got[1]) if got else "none")
    parts = [_file_sig(wallpaper_path()), _file_sig(TRANSCODED)]
    if wallpaper_path() is None:
        parts.append("color %d %d %d" % desktop_color())
    return " ; ".join(parts)


def _open_small(path, max_size):
    with Image.open(path) as im:
        im.draft("RGB", (max_size, max_size))      # big JPEGs: decode at a smaller size (much faster)
        im = im.convert("RGB")                     # (a GIF preview: its first frame)
        im.thumbnail((max_size, max_size))
        return im.copy()


def load(source="Windows wallpaper", max_size=480):
    """The picture as a small RGB image, or None (the reason is in last_problem)."""
    global last_problem
    last_problem = ""
    if source == "Screen":
        return grab_screen(max_size)
    if source == "Wallpaper Engine":
        got = we_wallpaper()
        if got is None:
            last_problem = ("Wallpaper Engine isn't installed here." if we_config() is None else
                            "Couldn't find the picture of Wallpaper Engine's current wallpaper.")
            return None
        return _open_small(got[1], max_size)
    p = wallpaper_path()
    if p is None:
        return Image.new("RGB", (max_size, max_size * 9 // 16), desktop_color())
    return _open_small(p, max_size)


def match_order(old, new):
    """Reorder `new` colors so each lands where the closest old color was (keeps lights steady when the
    screen changes a little). Extra new colors go at the end."""
    def rgb_(h):
        return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))
    left, out = list(new), []
    for o in old:
        if not left:
            break
        oc = rgb_(o)
        best = min(left, key=lambda c: sum((a - b) ** 2 for a, b in zip(oc, rgb_(c))))
        out.append(best)
        left.remove(best)
    return out + left


def difference(old, new):
    """0..255: how different two color lists are (biggest channel change per color, averaged; a color
    that is only in one of the lists counts as 60)."""
    if not old or not new:
        return 255
    def rgb_(h):
        return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))
    pairs = list(zip(old, new))
    extra = abs(len(old) - len(new))
    total = sum(max(abs(a - b) for a, b in zip(rgb_(o), rgb_(n))) for o, n in pairs) + 60 * extra
    return total / (len(pairs) + extra)


def blend(old, new, f):
    """The colors part way (f = 0..1) from `old` to `new` (for a smooth change on the lights)."""
    if not old:
        return list(new)
    out = []
    for i, n in enumerate(new):
        o = old[i % len(old)]
        a = [int(o[k:k + 2], 16) for k in (1, 3, 5)]
        b = [int(n[k:k + 2], 16) for k in (1, 3, 5)]
        out.append("#%02x%02x%02x" % tuple(round(x + (y - x) * f) for x, y in zip(a, b)))
    return out


def led_tune(rgb, strength=1.0):
    """Make a color look right on LEDs: full saturation and brightness (pale colors look white on LEDs).
    Real greys and whites stay as they are."""
    h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
    if s < 0.10:
        v = max(v, 0.85)
    else:
        s = s + (1 - s) * 0.95 * strength
        v = v + (1 - v) * strength
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    return (round(r * 255), round(g * 255), round(b * 255))


HUE_BINS = 72          # the color wheel in 5-degree steps
FAMILY = 2             # a color family = a hue +-2 steps (+-10 degrees)
APART = 4              # picked colors are at least 4 steps (20 degrees) apart
MAX_COLORS = 8


def analyze(img, count=None, vivid=True):
    """The picture's colors as [("#rrggbb", share of the picture 0..1)], main color first.

    count: how many colors (None = as many as the picture really has, up to MAX_COLORS).
    How: every pixel goes on a color wheel, colorful pixels counting extra (so a small bright detail,
    like a neon sign or a widget, isn't drowned out by a big dull area). Then the strongest hue is picked,
    everything within 20 degrees of it is set aside, the next strongest is picked, and so on, until the
    rest is too small to matter. Large light, washed-out areas (mist, clouds, white walls) add a soft
    tinted white. Each color is the average of its pixels, then made LED-ready if `vivid`."""
    im = img.convert("RGB")
    im.thumbnail((240, 240))
    rgbs, hsvs = list(im.getdata()), list(im.convert("HSV").getdata())
    n = len(rgbs) or 1
    mass, cnt = [0.0] * HUE_BINS, [0] * HUE_BINS
    sums = [[0.0, 0.0, 0.0] for _ in range(HUE_BINS)]
    mist = [0, 0, 0, 0]
    for rgb, (h, s, v) in zip(rgbs, hsvs):
        s_, v_ = s / 255, v / 255
        if v_ > 0.55 and s_ < 0.22:                     # light and washed out: mist, clouds, white
            mist[0] += 1
            mist[1] += rgb[0]
            mist[2] += rgb[1]
            mist[3] += rgb[2]
        c = s_ * v_                                     # how colorful (0 for black, white and grey)
        if s_ < 0.10 or v_ < 0.10 or c < 0.03:
            continue
        b = h * HUE_BINS // 256
        w = c ** 1.2
        mass[b] += w
        cnt[b] += 1
        acc = sums[b]
        acc[0] += rgb[0] * w
        acc[1] += rgb[1] * w
        acc[2] += rgb[2] * w
    total = sum(mass)
    limit = MAX_COLORS if count is None else max(1, min(MAX_COLORS, count))
    picked = []
    if total > 0:
        def family(i):
            return [(i + d) % HUE_BINS for d in range(-FAMILY, FAMILY + 1)]
        fam_mass = [sum(mass[j] for j in family(i)) for i in range(HUE_BINS)]
        free = [True] * HUE_BINS
        while len(picked) < limit:
            best = max((i for i in range(HUE_BINS) if free[i]), key=lambda i: fam_mass[i], default=None)
            if best is None or fam_mass[best] <= 0:
                break
            bins = family(best)
            m, k = sum(mass[j] for j in bins), sum(cnt[j] for j in bins)
            if picked and (m < 0.01 * total or k < 0.0015 * n):      # too little of it to matter
                break
            col = tuple(round(sum(sums[j][ch] for j in bins) / m) for ch in range(3))
            picked.append([led_tune(col) if vivid else col, k / n])
            for d in range(-APART, APART + 1):
                free[(best + d) % HUE_BINS] = False
    mist_col = None
    share = mist[0] / n
    if share >= 0.08:
        avg = [x / mist[0] for x in mist[1:]]
        if vivid:                                       # a soft white with the mist's own tint
            h, s, _ = colorsys.rgb_to_hsv(*(x / 255 for x in avg))
            avg = [x * 255 for x in colorsys.hsv_to_rgb(h, min(0.18, max(0.08, s)), 1.0)]
        mist_col = [tuple(round(x) for x in avg), share]
        if count is not None and len(picked) >= limit:  # no room: only if it is a big part of the picture
            if share >= 0.25 and len(picked) > 1 and share > min(p[1] for p in picked[1:]):
                picked.remove(min(picked[1:], key=lambda p: p[1]))
            else:
                mist_col = None
    if not picked:
        picked, mist_col = ([mist_col] if mist_col else [[(255, 255, 255), 1.0]]), None
    main = picked[0]

    def hue(p):
        return colorsys.rgb_to_hsv(*(x / 255 for x in p[0]))[0]
    # main color first, the others in hue order from it (smooth blends), the mist white last
    ordered = [main] + sorted(picked[1:], key=lambda p: (hue(p) - hue(main)) % 1.0) + ([mist_col] if mist_col else [])
    out, seen = [], set()
    for col, sh in ordered:
        hx = "#%02x%02x%02x" % col
        if hx not in seen:
            seen.add(hx)
            out.append((hx, round(sh, 3)))
    return out


def extract(img, count=None, vivid=True):
    """Just the colors of analyze()."""
    return [c for c, _ in analyze(img, count, vivid)]


def for_role(colors, role):
    """The part of the wallpaper colors a light uses (see ROLES)."""
    if not colors:
        return colors
    if role == "Main color":
        return colors[:1]
    if role == "Accents":
        return colors[1:] or colors[:1]
    return list(colors)


if __name__ == "__main__":
    print("Windows wallpaper:", wallpaper_path())
    print("Wallpaper Engine: ", we_wallpaper())
    for src in SOURCES:
        img = load(src)
        print(f"{src:18s}", extract(img) if img else last_problem)
