const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync,writeFileSync,mkdtempSync,rmSync} = require('node:fs');
const {tmpdir} = require('node:os');
const {join} = require('node:path');
const {spawnSync} = require('node:child_process');
const vm = require('node:vm');

const html = readFileSync('composer.html','utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
function boot(){
  const events={}, els={}, anchor={}, captures=[];
  for(const match of html.matchAll(/id="([^"]+)"/g)){
    els[match[1]]={value:'',checked:false,textContent:'',addEventListener(type,fn){events[type]=fn;}};
  }
  Object.assign(els.campaign,{value:'release'});
  Object.assign(els.shared,{value:'Shared <example>'});
  for(const [p,acct] of [['m','123'],['b','did:plc:synthetic']]){
    els[p+'-on'].checked=true;els[p+'-account'].value=acct;els[p+'-origin'].value='https://'+p+'.example';
  }
  anchor.click=()=>captures.push('download');
  const document={getElementById:id=>els[id],createElement:()=>anchor};
  const URL={createObjectURL:blob=>{captures.push(blob);return 'blob:synthetic';},revokeObjectURL:()=>{}};
  vm.runInNewContext(script,{document,URL,Blob,TextEncoder,setTimeout:()=>{}});
  return {events,els,captures};
}
test('shared text and override preview; export contains effective selected messages',async ()=>{
  const {events,els,captures}=boot();
  assert.equal(els['b-preview'].textContent,'Shared <example>');
  els['m-text'].value='Mastodon variant';
  events.input();
  assert.equal(els['m-preview'].textContent,'Mastodon variant');
  events.submit({preventDefault(){}});
  const manifest=JSON.parse(await captures[0].text());
  assert.deepEqual(manifest.targets.map(t=>[t.label,t.text]),[['mastodon','Mastodon variant'],['bluesky','Shared <example>']]);
  assert.match(manifest.created_at,/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/);
  assert.equal(captures[1],'download');
});
test('disabled target does not enter manifest; excessive content does not download',async ()=>{
  const {events,els,captures}=boot();
  els['b-on'].checked=false;
  events.input();
  assert.equal(els['b-preview'].textContent,'Not selected');
  els['m-text'].value='a'.repeat(501);
  events.submit({preventDefault(){}});
  assert.equal(captures.length,0);
  assert.match(els.status.textContent,/budget/);
  els['m-text'].value='OK';
  events.submit({preventDefault(){}});
  assert.equal(JSON.parse(await captures[0].text()).targets.length,1);
});

test('exported manifest works through Python CLI preview and fake publish replay',async ()=>{
  const {events,els,captures}=boot();
  els['m-text'].value='Platform-specific example';
  events.submit({preventDefault(){}});
  const dir=mkdtempSync(join(tmpdir(),'fanout-test-'));
  try {
    const path=join(dir,'manifest.json');writeFileSync(path,await captures[0].text());
    const python=process.env.PYTHON || 'python3';
    const preview=spawnSync(python,['-B','post_fanout.py','preview',path],{encoding:'utf8',timeout:10000});
    assert.equal(preview.status,0,preview.stderr);
    const result=JSON.parse(preview.stdout);
    assert.equal(result.targets[0].text,'Platform-specific example');
    assert.match(result.approval_sha256,/^[0-9a-f]{64}$/);
    const demo=spawnSync(python,['-B','post_fanout.py','simulate',path,'--lose-response','bluesky'],{encoding:'utf8',timeout:10000});
    assert.equal(demo.status,0,demo.stderr);
    const replay=JSON.parse(demo.stdout);
    assert.deepEqual(replay.synthetic_remote_writes,['mastodon','bluesky']);
    assert.deepEqual(replay.first,replay.repeat);
    assert.equal(replay.first[0].state,'unknown');
  } finally {rmSync(dir,{recursive:true,force:true});}
});

test('invalid account, origin, campaign and Unicode do not export',()=>{
  const invalid=[
    ['m-account','@demo',/numeric account ID/],
    ['b-account','@demo',/DID/],
    ['m-origin','http://mastodon.example',/HTTPS origin/],
    ['b-origin','https://bluesky.example/path',/HTTPS origin/],
    ['campaign','bad campaign',/Campaign ID/],
    ['shared','\ud800',/valid Unicode/],
    ['m-text','\ud800',/valid Unicode/],
    ['shared','\u0085',/Enter shared text/],
    ['m-text','\u001c',/text budget/],
    ['campaign','bad\n',/Campaign ID/],
    ['b-origin','https://user:secret@bluesky.example',/HTTPS origin/],
    ['m-account','1'.repeat(41),/numeric account ID/],
  ];
  for(const [field,value,error] of invalid){
    const {events,els,captures}=boot();
    els[field].value=value;
    events.submit({preventDefault(){}});
    assert.equal(captures.length,0,field+' must not download');
    assert.match(els.status.textContent,error);
  }
});

test('campaign pattern compiles with native HTML v-mode and allows hyphens',()=>{
  const pattern=html.match(/id="campaign"[^>]*pattern="([^"]+)"/)[1];
  const re=new RegExp('^(?:'+pattern+')$','v');
  assert.equal(re.test('my-launch'),true);
  assert.equal(re.test('bad campaign'),false);
});

test('oversized shared text cannot bypass overall manifest limit with overrides',()=>{
  const {events,els,captures}=boot();
  els.shared.value='x'.repeat(131072);
  els['m-text'].value='short';
  els['b-text'].value='short';
  events.submit({preventDefault(){}});
  assert.equal(captures.length,0);
  assert.match(els.status.textContent,/128 KiB/);
});
