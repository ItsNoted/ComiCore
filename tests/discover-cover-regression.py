import discover_cv_covers as c
v={'volume':{'id':42},'issue_number':'002','store_date':'2026-12-23','cover_date':'2027-02-01','id':123}
assert c.exact_issue([v],42,'2',2026)==v
assert c.exact_issue([v],42,'3',2026) is None
assert c.exact_issue([v],42,'2',2025) is None
assert c.exact_issue([v,v],42,'2',2026) is None
assert c.safe_image('https://comicvine.gamespot.com/a/uploads/scale_medium/123.jpg')
assert not c.safe_image('https://comicvine.gamespot.com.evil.example/a/uploads/123.jpg')
assert c.safe_source_image('https://getcomics.org/share/uploads/2026/12/fixture.jpg')
assert not c.safe_source_image('https://getcomics.org/dls/fixture.jpg')
assert not c.safe_source_image('https://getcomics.org.evil.example/share/uploads/fixture.jpg')
print('PASS: exact issue matching and bounded cover URL validation')
