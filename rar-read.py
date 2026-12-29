"""Stream one named image member from libarchive; never writes archive contents."""
import ctypes as C,ctypes.util,sys,os
lib=C.CDLL(ctypes.util.find_library('archive') or 'libarchive.so.13')
P=C.c_void_p; CP=C.c_char_p; SZ=C.c_size_t
def fun(name,typ,args):
 f=getattr(lib,name);f.restype=typ;f.argtypes=args;return f
new=fun('archive_read_new',P,[]);formats=fun('archive_read_support_format_all',C.c_int,[P]);filters=fun('archive_read_support_filter_all',C.c_int,[P]);op=fun('archive_read_open_filename',C.c_int,[P,CP,SZ]);next_header=fun('archive_read_next_header',C.c_int,[P,C.POINTER(P)]);name=fun('archive_entry_pathname',CP,[P]);size=fun('archive_entry_size',C.c_longlong,[P]);read=fun('archive_read_data',C.c_ssize_t,[P,P,SZ]);skip=fun('archive_read_data_skip',C.c_int,[P]);free=fun('archive_read_free',C.c_int,[P]);err=fun('archive_error_string',CP,[P])
a=new();listing=sys.argv[2]=='--list';target=os.fsencode(sys.argv[2]);max_size=40*1024*1024;entries=0
try:
 formats(a);filters(a)
 if op(a,os.fsencode(sys.argv[1]),65536)<0:raise OSError(err(a))
 entry=P()
 while True:
  code=next_header(a,C.byref(entry))
  if code==1:
   if listing:break
   raise KeyError('Archive member not found')
  if code<-20:raise OSError(err(a))
  if listing:
   raw=name(entry);n=size(entry);entries+=1
   if entries>20000:raise ValueError('Too many archive members')
   if raw and b'\r' not in raw and b'\n' not in raw and 0<n<=max_size:
    print('Path = '+os.fsdecode(raw)+'\nSize = '+str(n)+'\nFolder = -\nEncrypted = -\n')
   if skip(a)<-20:raise OSError(err(a))
   continue
  if name(entry)!=target:
   if skip(a)<-20:raise OSError(err(a))
   continue
  if not 0<size(entry)<=max_size:raise ValueError('Invalid page size')
  buf=C.create_string_buffer(65536);total=0
  while True:
   n=read(a,buf,len(buf))
   if n==0:break
   if n<0:raise OSError(err(a))
   total+=n
   if total>max_size:raise ValueError('Page exceeds safe size')
   sys.stdout.buffer.write(buf.raw[:n])
  sys.stdout.buffer.flush();break
finally:free(a)
