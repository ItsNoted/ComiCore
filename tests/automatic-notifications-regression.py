"""No network: exercise persisted preference and fake ntfy transport."""
import pathlib,sys,tempfile,threading,time
root=pathlib.Path(__file__).resolve().parent.parent/'backend'
if root.is_dir():sys.path.insert(0,str(root))
import release_notifications as rn
with tempfile.TemporaryDirectory() as tmp:
    rn.DB=pathlib.Path(tmp)/'prefs.sqlite3'
    start=threading.Thread.start;threading.Thread.start=lambda self:None
    try:import downloads as dl
    finally:threading.Thread.start=start
    dl.HISTORY=pathlib.Path(tmp)/'downloads.json'
    dl.JOBS.clear()
    sent=[]
    dl.send_automatic_notification=lambda j,destination:sent.append(j['id'])
    assert not rn.ntfy_settings()['configured']
    assert rn.set_ntfy_settings('https://example.invalid','fixture',now=5)['configured']
    for bad in ('https://user:pass@example.invalid','file:///etc/passwd','https://example.invalid?x=1'):
        try:rn.set_ntfy_settings(bad,'fixture');raise AssertionError('Invalid URL accepted')
        except ValueError:pass
    def job(id,finished,origin='automatic',filed=True):
        dl.JOBS[id]=dict(id=id,origin=origin,status='complete',filed=filed,finished=finished,ntfy_status='pending',ntfy_next=0)
    assert rn.state()['automatic_download'] is False
    rn.set_preference('issue',True,now=10);rn.set_preference('bundle',True,now=10)
    job('off',20);dl.automatic_notification_pass()
    assert not sent and dl.JOBS['off']['ntfy_status']=='suppressed'
    rn.set_preference('automatic_download',True,now=30)
    job('older',29);job('new',31);job('manual',32,'manual');job('unfiled',32,filed=False)
    dl.automatic_notification_pass();dl.automatic_notification_pass()
    assert sent==['new'] and dl.JOBS['older']['ntfy_status']=='suppressed'
    assert rn.state()['issue'] and rn.state()['bundle']
    rn.set_preference('automatic_download',False,now=40)
    job('during-off',41)
    rn.set_preference('automatic_download',True,now=42)
    job('after-reenable',43);dl.automatic_notification_pass()
    assert sent==['new','after-reenable']
    assert dl.JOBS['during-off']['ntfy_status']=='suppressed'
    rn.set_preference('automatic_download',False,now=44)
    job('off-again',45);dl.automatic_notification_pass()
    assert sent==['new','after-reenable'] and not rn.state()['automatic_download']
    assert rn.state()['issue'] and rn.state()['bundle']
    rn.set_preference('automatic_download',True,now=46)
    job('old-destination',47)
    rn.set_ntfy_settings('https://other.invalid','other',now=48)
    job('new-destination',49);dl.automatic_notification_pass()
    assert sent==['new','after-reenable','new-destination']
    assert dl.JOBS['old-destination']['ntfy_status']=='suppressed'
    rn.set_ntfy_settings('','',now=50)
    job('no-config',51);dl.automatic_notification_pass()
    assert dl.JOBS['no-config']['ntfy_status']=='suppressed'
print('PASS: opt-in, independent flags, one notification per filing, no replay, manual/unfiled excluded')
