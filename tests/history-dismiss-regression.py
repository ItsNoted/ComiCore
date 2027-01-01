import pathlib,tempfile,json
import server,downloads
with tempfile.TemporaryDirectory() as d:
 p=pathlib.Path(d);server.HISTORY_VISIBILITY=p/'visibility.json';server.DATA=p
 archive=p/'fixture.zip';archive.write_bytes(b'fixture archive')
 held='a'*32;active='b'*32;filed='c'*32;inbox='d'*32
 downloads.JOBS.clear()
 downloads.JOBS.update({held:{'id':held,'status':'complete','filed':False,'target':{'kind':'bundle','release_page':'https://getcomics.org/other-comics/fixture-pack/'},'error':'Held','filename':archive.name,'location':str(archive)},active:{'id':active,'status':'downloading','filed':False},filed:{'id':filed,'status':'complete','filed':True},inbox:{'id':inbox,'status':'complete','filed':False,'target':None,'error':None}})
 before=json.dumps(downloads.JOBS,sort_keys=True)
 assert server.dismiss_unfiled_history(held)['hidden_unfiled_ids']==[held]
 assert server.history_visibility()['hidden_unfiled_ids']==[held]
 assert server.dismissed_bundle_pages()==['https://getcomics.org/other-comics/fixture-pack']
 assert not downloads.bundle_is_blocked('https://getcomics.org/other-comics/fixture-pack/')
 downloads.JOBS[held]['status']='filing'
 assert server.dismissed_bundle_pages()==['https://getcomics.org/other-comics/fixture-pack']
 downloads.JOBS[held]['status']='complete'
 downloads.JOBS[held]['filed']=True
 assert server.dismissed_bundle_pages()==[]
 downloads.JOBS[held]['filed']=False
 assert server.clear_history_view('failed')['hidden_unfiled_ids']==[held]
 for ident in (active,filed,inbox,'e'*32,'not-an-id'):
  try:server.dismiss_unfiled_history(ident)
  except ValueError:pass
  else:raise AssertionError(ident)
 assert json.dumps(downloads.JOBS,sort_keys=True)==before and archive.read_bytes()==b'fixture archive'
 assert server.dismiss_unfiled_history(held,False)['hidden_unfiled_ids']==[]
 assert server.dismissed_bundle_pages()==[]
 assert json.dumps(downloads.JOBS,sort_keys=True)==before and archive.is_file()
 print('PASS: Clear/Restore affects history visibility only, retains archive/job, rejects active/filed/unknown entries, preserves other history cutoffs; hides exact bundle during auto retry, reappears after restore or filing without blocklisting.')

# Actual staged removal/move affects only the matching unfiled archive, not library files.
with tempfile.TemporaryDirectory() as d:
 p=pathlib.Path(d);downloads.DATA=p;downloads.OUT=p/'downloads';downloads.OUT.mkdir();downloads.HISTORY=p/'history.json';downloads.QUEUE_STATE=p/'queue-state.json';downloads.JOBS.clear()
 def stage(ident,name):
  f=downloads.OUT/name;f.write_bytes(b'fixture')
  j={'id':ident,'filename':name,'status':'complete','created':1,'filed':False,'received':7,'location':str(f),'target':{'kind':'bundle'},'error':'Held'}
  downloads.JOBS[ident]=j;return f,j
 a,job=stage('a'*32,'delete.cbz')
 try:downloads.manage_staged('a'*32,'delete',False);raise AssertionError('unconfirmed deletion')
 except ValueError:pass
 assert a.exists() and downloads.public(job)['staged_file']
 b,job2=stage('b'*32,'move.cbz')
 assert downloads.manage_staged('b'*32,'move',True)['status']=='moved'
 assert not b.exists() and (p/'review-downloads'/'move.cbz').read_bytes()==b'fixture'
 assert downloads.manage_staged('a'*32,'delete',True)['status']=='discarded' and not a.exists()
 c,job3=stage('c'*32,'filed.cbz');job3['filed']=True
 try:downloads.manage_staged('c'*32,'delete',True);raise AssertionError('filed archive deleted')
 except ValueError:pass
 assert c.exists()
 assert downloads.set_queue_paused(True)['paused'] and downloads.queue_usage()['paused']
 assert downloads.set_queue_paused(False)=={'paused':False}
 print('PASS: staged move/delete confirmation, filed protection, persistent queue pause.')
