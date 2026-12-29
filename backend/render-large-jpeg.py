import io,resource,sys,warnings
from PIL import Image,ImageOps
resource.setrlimit(resource.RLIMIT_AS,(512*1024**2,512*1024**2))
resource.setrlimit(resource.RLIMIT_CPU,(20,20))
Image.MAX_IMAGE_PIXELS=60_000_000
data=sys.stdin.buffer.read(40*1024**2+1)
if len(data)>40*1024**2 or not data.startswith(b'\xff\xd8'):raise ValueError('Unsupported large page')
thumb=sys.argv[1]=='thumb'
with warnings.catch_warnings():
 warnings.simplefilter('ignore',Image.DecompressionBombWarning)
 with Image.open(io.BytesIO(data)) as im:
  if im.format!='JPEG' or not 0<im.width*im.height<=120_000_000 or max(im.size)>20000:raise ValueError('Large JPEG too large')
  im.draft('RGB',(384,576) if thumb else (2200,3200))
  if im.width*im.height>45_000_000:raise ValueError('JPEG did not downsample sufficiently')
  im=ImageOps.exif_transpose(im);im.thumbnail((384,576) if thumb else (2200,3200))
  out=io.BytesIO();im.convert('RGB').save(out,'JPEG',quality=84 if thumb else 92,optimize=True)
sys.stdout.buffer.write(out.getvalue())
