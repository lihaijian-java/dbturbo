"""Compact vector language shared by our navigation, actions and app icon."""
from functools import lru_cache
from PySide6.QtCore import Qt,QRectF,QSize
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtGui import QIcon,QPixmap,QPainter
from runtime import BASE
INK='#172E36'
SEA='#08786B'
SECOND='#526872'
MINT='#5CE6C5'

GLYPHS={
 'new':'<path d="M4 6C4 2 20 2 20 6S4 10 4 6ZM4 6v6c0 2 4 3 7 3M20 6v4M4 12v6c0 1.7 3.5 3 7 3M18 13v8M14 17h8"/>',
 'db':'<ellipse cx="12" cy="5.5" rx="8" ry="3.2"/><path d="M4 5.5v13c0 4.3 16 4.3 16 0v-13M4 12c0 4.3 16 4.3 16 0"/>',
 'past':'<path d="M3 11a9 9 0 1 1 2 6M3 5v6h6M12 7v6l3 1.8"/>',
 'chip':'<rect x="5" y="5" width="14" height="14" rx="3"/><rect x="9" y="9" width="6" height="6" rx="1"/><path d="M9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3"/>',
 'help':'<circle cx="12" cy="12" r="9"/><path d="M9 9a3 3 0 1 1 4 2.83c-.9.35-1 1-1 2.1M12 17h.01"/>',
 'shield':'<path d="M12 2c2.4 2 5.5 3 8 3v6.7c0 4.5-4 8-8 10.3-4-2.3-8-5.8-8-10.3V5c2.5 0 5.6-1 8-3ZM8.7 11.7l2.3 2.5 4.6-4.7"/>',
 'file':'<path d="M13 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9ZM13 3v6h7M8 13h8M8 17h5"/>',
 'upload':'<path d="M12 16V3M7 8l5-5 5 5M4 14v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4"/>',
 'folder':'<path d="M3 8V6a2 2 0 0 1 2-2h5l2.4 2.5H19a2 2 0 0 1 2 2V10M3 10h19l-2 9.3H4Z"/>',
 'link':'<path d="M9.5 14.5 14.5 9.5M8 9l4-4a5 5 0 0 1 7 7l-3 3M16 15l-4 4a5 5 0 0 1-7-7l3-3"/>',
 'plug':'<path d="M14 6l4 4m-7-1 4.5-4.5M15 13l4.5-4.5M8 8l8 8-3.5 3.5a5.66 5.66 0 0 1-8-8ZM3 21l3-3M11 5l8 8"/>',
 'arrow':'<path d="M4 12h16M13 5l7 7-7 7"/>',
 'chev':'<path d="m9 5 7 7-7 7"/>',
 'down':'<path d="m5 9 7 7 7-7"/>',
 'back':'<path d="M20 12H4M11 5l-7 7 7 7"/>',
 'tune':'<path d="M4 7h4M12 7h8M4 17h8M16 17h4"/><circle cx="10" cy="7" r="2.5"/><circle cx="14" cy="17" r="2.5"/>',
 'lock':'<rect x="5" y="10" width="14" height="11" rx="2.5"/><path d="M8 10V7a4 4 0 0 1 8 0v3M12 14v3"/>',
 'check':'<path d="m5 12 4.5 4.5L19 7"/>',
 'ok':'<circle cx="12" cy="12" r="9"/><path d="m8 12 2.6 2.8 5.5-5.6"/>',
 'error':'<circle cx="12" cy="12" r="9"/><path d="M12 7v6M12 16.5v.1"/>',
 'eye':'<path d="M2 12s3.7-7 10-7 10 7 10 7-3.7 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>',
 'hidden':'<path d="m3 3 18 18M16.4 18A10 10 0 0 1 12 19C5.7 19 2 12 2 12a19 19 0 0 1 4.2-4.9M10 5.2A11 11 0 0 1 12 5c6.3 0 10 7 10 7s-.9 1.6-2.6 3.4M9.9 9.9A3 3 0 0 0 14 14"/>',
 'plus':'<path d="M12 4v16M4 12h16"/>',
 'close':'<path d="m6 6 12 12M18 6 6 18"/>',
 'trash':'<path d="M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7M14 10v7"/>',
 'copy':'<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M15 5V4a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v11a1 1 0 0 0 1 1"/>',
 'refresh':'<path d="M4 11a8 8 0 0 1 14-4l2 3M20 4v6h-6M20 13A8 8 0 0 1 6 17l-2-3M4 20v-6h6"/>',
 'play':'<path d="M7 4 20 12 7 20Z"/>',
 'pause':'<path d="M8 5v14M16 5v14" stroke-width="3"/>',
 'search':'<circle cx="10" cy="10" r="6.5"/><path d="m15 15 5.5 5.5"/>',
 'info':'<circle cx="12" cy="12" r="9"/><path d="M12 7v.1M11 11h1v6h1"/>',
 'timer':'<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',
 'table':'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18M3 14h18M10 9v11"/>',
 'activity':'<path d="M2 12h5l3-8 4 16 3-8h5"/>',
 'laptop':'<rect x="4" y="4" width="16" height="12" rx="2"/><path d="M2 19h20"/>',
 'layers':'<path d="M12 3 2 8l10 5 10-5ZM2 12l10 5 10-5M2 16l10 5 10-5"/>',
 'scan':'<path d="M3 9V5a2 2 0 0 1 2-2h4M15 3h4a2 2 0 0 1 2 2v4M21 15v4a2 2 0 0 1-2 2h-4M9 21H5a2 2 0 0 1-2-2v-4M5 12h14"/>',
 'bolt':'<path d="m13 2-10 12h8l-1 8 11-13h-9Z"/>'
}

BRAND="""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
<defs><linearGradient id="g" x1="0" y1="0" x2="0.93" y2="1"><stop stop-color="#0DB59C"/><stop offset="1" stop-color="#00574F"/></linearGradient></defs>
<rect x="2" y="2" width="124" height="124" rx="30" fill="url(#g)"/>
<ellipse cx="56" cy="36" rx="35" ry="14" fill="#F6FFFD"/>
<path d="M21 48C29 54 42 57 56 57C66 57 75 55 82 53L65 73L56 74C37 74 21 68 21 60Z" fill="#C6FFF1"/>
<path d="M21 72C29 78 43 81 56 81H57L54 85H70L64 98L56 99C37 99 21 93 21 85Z" fill="#80E9D0"/>
<path d="M101 44L68 79H86L76 109L112 68H94Z" fill="#FFF6B0" stroke="#FFF6B0" stroke-width="3" stroke-linejoin="round"/>
</svg>"""
def svg(name,color,width=1.8):
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="'+color+
            '" stroke-width="'+str(width)+'" stroke-linecap="round" stroke-linejoin="round">'+GLYPHS[name]+'</svg>')

def picture(xml,size,ratio=2):
    pixmap=QPixmap(size*ratio,size*ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    render=QSvgRenderer(xml.encode())
    painter=QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    render.render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(ratio)
    return pixmap

@lru_cache(maxsize=160)
def glyph(name,color=SECOND,size=18):
    return picture(svg(name,color),size)

@lru_cache(maxsize=96)
def icon(name,color=SECOND,size=18):
    return QIcon(glyph(name,color,size))
