"""Render our own vector branding at native icon sizes, in the verified Windows runtime."""
import os,sys
from pathlib import Path
root=Path(__file__).resolve().parents[1]
b=root/'build'
if '--convert' in sys.argv:
    from PIL import Image
    img=Image.open(b/'app.png').convert('RGBA')
    img.save(b/'icon.ico',format='ICO',sizes=[(n,n) for n in (16,24,32,40,48,64,128,256)])
    img.save(b/'icon.icns',format='ICNS')
else:
    sys.path[:0]=[str(root/'source'),str(b/'win/lib')]
    for f in (b/'win/lib/shiboken6',b/'win/lib/PySide6'):
        os.add_dll_directory(str(f))
    os.environ['QT_QPA_PLATFORM']='offscreen'
    os.environ['QT_PLUGIN_PATH']=str(b/'win/lib/PySide6/plugins')
    from PySide6.QtWidgets import QApplication
    from art import BRAND,picture,svg
    app=QApplication([])
    assert picture(BRAND,1024,1).save(str(b/'app.png'))
    for tag,color in (('down','#607571'),('check','#FFFFFF')):
        pic=picture(svg(tag,color,2.7),32,1)
        assert pic.save(str(b/(tag+'.png')))
