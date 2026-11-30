"""Icona FreeWorks: cubo in proiezione ortografica (yaw 45 gradi), faccia sinistra blu col logo
FreeCAD, faccia destra rossa con la W. Uso: python3 make_icon.py <elevazione_gradi> <lato_silhouette_px> <out.svg>
Isometrica vera = elevazione 35.264; 20 gradi = sagoma quadrata (larga quanto alta)."""
import math, sys

LOGO = """<path d="m 22,3.9997423 -3.999742,4.0002581 h -8 V 10.999806 H 14 v 4.000259 h -3.999742 v 4.999678 L 5.9999997,24 h 4.0503843 c 0.30326,-1e-6 0.571883,-0.195269 0.66559,-0.48369 l 0.723985,-2.22828 c 0.06925,-0.213087 0.236489,-0.379833 0.449583,-0.449065 l 0.556553,-0.180868 c 0.213108,-0.06926 0.446577,-0.03248 0.627866,0.09922 l 1.894968,1.377173 c 0.245331,0.178232 0.57787,0.178229 0.823203,0 l 1.698598,-1.234547 c 0.245363,-0.178242 0.347963,-0.493948 0.254247,-0.782378 l -0.723984,-2.22828 c -0.06926,-0.213109 -0.03197,-0.446575 0.09974,-0.627866 l 0.344164,-0.473355 c 0.131697,-0.181276 0.34179,-0.288856 0.565855,-0.28887 l 2.343001,5.1e-4 c 0.303278,10e-6 0.571885,-0.19577 0.66559,-0.484207 l 0.649054,-1.996771 c 0.0937,-0.288413 -0.0089,-0.60465 -0.254247,-0.782895 L 19.538664,11.858666 C 19.357381,11.726957 19.250306,11.516889 19.250311,11.292812 V 10.70732 c 1.9e-5,-0.224072 0.107062,-0.434681 0.288353,-0.566372 L 21.711646,8.5622376 C 21.892924,8.4305313 21.999999,8.219938 22,7.9958659 Z" fill="#418fde" fill-rule="evenodd"/>
<path d="m 18,0 -4,4 h 4 V 8 L 22,4 V 0 Z M 6,16 2,20 v 4 h 4 l 4,-4 H 6 Z" fill="#ff585d" fill-rule="evenodd"/>
<path d="M 6,0 2,4 V 20 L 6,16 V 4 h 8 l 4,-4 z" fill="#cb333b" fill-rule="evenodd"/>
<path d="M 5.9999997,19.999743 H 10.000258 V 15.000065 H 14 V 10.999806 H 10.000258 V 8.0000004 h 8 V 3.9997423 H 5.9999997 Z" fill="#fefefe" fill-rule="evenodd"/>"""
W = '<polygon points="12,22 28,22 36,60 44,30 56,30 64,60 72,22 88,22 73,80 57,80 50,52 43,80 27,80" fill="#ffffff"/>'


def build(elev, side):
    e = math.radians(elev)
    c45 = math.cos(math.radians(45))

    def proj(x, y, z):                   # schermo: X a destra, Y in alto
        return (x - z) * c45, y * math.cos(e) + (x + z) * c45 * math.sin(e)   # il retro sta piu' in alto

    pts = {k: proj(*v) for k, v in {
        "ftop": (0, 1, 0), "fbot": (0, 0, 0), "ltop": (0, 1, 1), "lbot": (0, 0, 1),
        "rtop": (1, 1, 0), "rbot": (1, 0, 0), "back": (1, 1, 1)}.items()}
    xs = [p[0] for p in pts.values()]; ys = [p[1] for p in pts.values()]
    k = side / max(max(xs) - min(xs), max(ys) - min(ys))
    cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    S = {n: (512 + (p[0] - cx) * k, 512 - (p[1] - cy) * k) for n, p in pts.items()}   # SVG, y in basso

    def poly(*names):
        return " ".join("%.1f,%.1f" % S[n] for n in names)

    def face(origin, right, down):       # matrice che porta il 100x100 locale sulla faccia
        o, r, d = S[origin], S[right], S[down]
        return "matrix(%.4f %.4f %.4f %.4f %.2f %.2f)" % (
            (r[0] - o[0]) / 100, (r[1] - o[1]) / 100, (d[0] - o[0]) / 100, (d[1] - o[1]) / 100, o[0], o[1])

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 1024 1024">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#f4f5f7"/><stop offset="1" stop-color="#d9dce2"/></linearGradient>
    <linearGradient id="top" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#f0444a"/><stop offset="1" stop-color="#d9262e"/></linearGradient>
    <linearGradient id="right" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#c41a22"/><stop offset="1" stop-color="#9e1118"/></linearGradient>
    <linearGradient id="left" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#2f6fd6"/><stop offset="1" stop-color="#1d4fa8"/></linearGradient>
    <clipPath id="squircle"><rect x="100" y="100" width="824" height="824" rx="185"/></clipPath>
  </defs>
  <rect x="100" y="100" width="824" height="824" rx="185" fill="url(#bg)"/>
  <g clip-path="url(#squircle)">
    <polygon points="{poly('ftop', 'rtop', 'back', 'ltop')}" fill="url(#top)"/>
    <polygon points="{poly('ftop', 'rtop', 'rbot', 'fbot')}" fill="url(#right)"/>
    <polygon points="{poly('ltop', 'ftop', 'fbot', 'lbot')}" fill="url(#left)"/>
    <g transform="{face('ltop', 'ftop', 'lbot')}"><g transform="translate(17 10) scale(3.3333) translate(-2 0)">{LOGO}</g></g>
    <g transform="{face('ftop', 'rtop', 'fbot')}">{W}</g>
    <polyline points="{poly('ltop', 'ftop', 'rtop')}" fill="none" stroke="#ffffff" stroke-opacity="0.35" stroke-width="6" stroke-linejoin="round"/>
    <line x1="{S['ftop'][0]:.1f}" y1="{S['ftop'][1]:.1f}" x2="{S['fbot'][0]:.1f}" y2="{S['fbot'][1]:.1f}" stroke="#000" stroke-opacity="0.18" stroke-width="6"/>
  </g>
</svg>
'''


if __name__ == "__main__":
    open(sys.argv[3], "w").write(build(float(sys.argv[1]), float(sys.argv[2])))


def build_fill(edge, logo=(56, 38, 44), w=(44, 38, 46), elev=35.264, oy=512, full=False):
    """Il cubo copre tutto lo squircle (nessuno sfondo): spigolo frontale-alto al centro, lato della faccia
    `edge` px; macOS ritaglia comunque a squircle. logo/w = (u, v, altezza) del contenuto in coordinate
    locali 100x100 della faccia (u verso lo spigolo comune per il logo, dallo spigolo per la W)."""
    e = math.radians(elev)
    c45 = math.cos(math.radians(45))

    def proj(x, y, z):
        return (x - z) * c45, y * math.cos(e) + (x + z) * c45 * math.sin(e)

    raw = {k: proj(*v) for k, v in {
        "ftop": (0, 1, 0), "fbot": (0, 0, 0), "ltop": (0, 1, 1), "lbot": (0, 0, 1),
        "rtop": (1, 1, 0), "rbot": (1, 0, 0), "back": (1, 1, 1)}.items()}
    o = raw["ftop"]
    S = {n: (512 + (p[0] - o[0]) * edge, oy - (p[1] - o[1]) * edge) for n, p in raw.items()}

    def poly(*names):
        return " ".join("%.1f,%.1f" % S[n] for n in names)

    def face(origin, right, down):
        a, r, d = S[origin], S[right], S[down]
        return "matrix(%.4f %.4f %.4f %.4f %.2f %.2f)" % (
            (r[0] - a[0]) / 100, (r[1] - a[1]) / 100, (d[0] - a[0]) / 100, (d[1] - a[1]) / 100, a[0], a[1])

    lu, lv, lh = logo
    lk = lh / 24.0                                   # il logo FreeCAD e' alto 24 unita', largo 20
    logo_tf = "translate(%.2f %.2f) scale(%.4f) translate(-12 -12)" % (lu, lv, lk)
    wu, wv, wh = w
    wk = wh / 58.0                                   # la W e' 76x58 attorno a (50,51)
    w_tf = "translate(%.2f %.2f) scale(%.4f) translate(-50 -51)" % (wu, wv, wk)
    clip = '<rect x="0" y="0" width="1024" height="1024"/>' if full else \
        '<rect x="100" y="100" width="824" height="824" rx="185"/>'
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 1024 1024">
  <defs>
    <linearGradient id="top" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#f0444a"/><stop offset="1" stop-color="#d9262e"/></linearGradient>
    <linearGradient id="right" gradientUnits="userSpaceOnUse" x1="0" y1="{oy}" x2="0" y2="1024"><stop offset="0" stop-color="#c41a22"/><stop offset="1" stop-color="#9e1118"/></linearGradient>
    <linearGradient id="left" gradientUnits="userSpaceOnUse" x1="0" y1="{oy}" x2="0" y2="1024"><stop offset="0" stop-color="#2f6fd6"/><stop offset="1" stop-color="#1d4fa8"/></linearGradient>
    <linearGradient id="topu" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="0" y2="{oy}"><stop offset="0" stop-color="#f0474d"/><stop offset="1" stop-color="#dc2a32"/></linearGradient>
    <clipPath id="squircle">{clip}</clipPath>
  </defs>
  <g clip-path="url(#squircle)">
    <polygon points="{poly('ftop', 'rtop', 'back', 'ltop')}" fill="url(#topu)"/>
    <polygon points="{poly('ftop', 'rtop', 'rbot', 'fbot')}" fill="url(#right)"/>
    <polygon points="{poly('ltop', 'ftop', 'fbot', 'lbot')}" fill="url(#left)"/>
    <g transform="{face('ltop', 'ftop', 'lbot')}"><g transform="{logo_tf}">{LOGO}</g></g>
    <g transform="{face('ftop', 'rtop', 'fbot')}"><g transform="{w_tf}">{W}</g></g>
    <polyline points="{poly('ltop', 'ftop', 'rtop')}" fill="none" stroke="#ffffff" stroke-opacity="0.35" stroke-width="6" stroke-linejoin="round"/>
    <line x1="{S['ftop'][0]:.1f}" y1="{S['ftop'][1]:.1f}" x2="{S['fbot'][0]:.1f}" y2="{S['fbot'][1]:.1f}" stroke="#000" stroke-opacity="0.18" stroke-width="6"/>
  </g>
</svg>
'''
