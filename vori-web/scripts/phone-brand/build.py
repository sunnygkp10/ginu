from PIL import Image, ImageDraw
import math
R=__import__('os').path.abspath(__import__('os').path.join(__import__('os').path.dirname(__file__),'../../..'))+'/'
BG=(5,5,5)
mark=Image.open(R+'vori-web/public/icon-source/mark-master.png').convert('RGBA')
mark=mark.crop(mark.getbbox())
raw=Image.open('/tmp/phonelogo/lockup_raw.png').convert('RGBA'); lock=raw.crop(raw.getbbox())
def fit(img,w):
    return img.resize((w,round(img.height*w/img.width)),Image.LANCZOS)
# lockup canvas 1122x300 as before
lk=fit(lock,1000); c=Image.new('RGBA',(1122,300),(0,0,0,0)); c.alpha_composite(lk,((1122-lk.width)//2,(300-lk.height)//2))
c.save(R+'vori-ios/Assets.xcassets/GinuLockup.imageset/GinuLockup.png')
c.save(R+'vori-android/app/src/main/res/drawable-nodpi/ginu_lockup.png')
# iOS icon: full-bleed square, no alpha, mark 88%*0.94 width
S=1024; m=fit(mark,round(S*0.88*0.94)); ic=Image.new('RGB',(S,S),BG)
ic.paste(m,((S-m.width)//2,(S-m.height)//2),m)
ic.save(R+'vori-ios/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png')
# Android foreground: transparent 1024 (=108dp), mark inside 72dp safe circle
a=mark.width/mark.height; b=(1/3)/math.sqrt(a*a+1); w=round(2*a*b*S*0.94)
m=fit(mark,w); fg=Image.new('RGBA',(S,S),(0,0,0,0)); fg.alpha_composite(m,((S-m.width)//2,(S-m.height)//2))
fg.save(R+'vori-android/app/src/main/res/drawable-nodpi/ic_launcher_foreground.png')
# Android 12 splash icon: 288dp canvas, lockup inside the 192dp visible circle
a2=lock.width/lock.height; w2=round(1152*(192/288)*0.94/math.sqrt(1+1/a2**2))
l2=fit(lock,w2); sp=Image.new('RGBA',(1152,1152),(0,0,0,0)); sp.alpha_composite(l2,((1152-l2.width)//2,(1152-l2.height)//2))
sp.save(R+'vori-android/app/src/main/res/drawable-nodpi/ginu_splash.png')
print(w,w2)
