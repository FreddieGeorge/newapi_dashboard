// Run from the project directory with Playwright and local Edge.
const { chromium } = require('playwright');
const fs = require('node:fs'), http = require('node:http'), assert = require('node:assert/strict');
const fixture = process.argv[2];
const root = fixture, originalPage = process.argv[3];
let legacy = false, requests = [], broken = '', override, slow = false;
const server = http.createServer((req, res) => {
  const path = new URL(req.url, 'http://localhost').pathname.slice(1);
  requests.push(path);
  if (path === 'data/quotas.json') {
    return res.end(JSON.stringify({
      version:1, updatedAt:new Date().toISOString(), currency:{quotaPerUnit:1000,displayRate:2},
      items:[150,200,100,120,130,140].map((limit,id)=>({
        id,name:id===0?'Member00':'Extra'+id,periodType:'days',periodDays:15,unit:'cny',
        limit:limit*500, used:limit*250, remaining:limit*250, resetAt:1800000000
      }))
    }));
  }
  const name = path === '' ? 'index.html' : path === 'old' ? originalPage || 'index.html'
    : path.startsWith('vendor/') ? path
    : path.startsWith('data/') ? root + path.slice(4) : '';
  if (!name || !fs.existsSync(name) || (broken && path.includes(broken))) return res.writeHead(404).end();
  if (path === 'data/index.json' && legacy) {
    const index = JSON.parse(fs.readFileSync(name));
    index.months.forEach(m => { delete m.summary; delete m.dataVersion; });
    return res.writeHead(200).end(JSON.stringify(index));
  }
  const payload = override && path === 'data/index.json' ? JSON.stringify(override) : fs.readFileSync(name);
  const send = () => res.writeHead(200, {'Content-Type': name.endsWith('.html') ? 'text/html;charset=utf-8'
    : name.endsWith('.js') ? 'application/javascript' : 'application/json', 'Cache-Control':'no-store'}).end(payload);
  if (slow && path.includes('2026-07')) setTimeout(send, 400);
  else send();
});
async function test(browser) {
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', e => {errors.push(e.message);console.error(e.message)});
  await page.addInitScript(() => {
    window.timers = [];
    window.setInterval = cb => window.timers.push(cb);
  });
  const goto = async old => {
    legacy = old && !originalPage;
    await page.goto('http://127.0.0.1:' + server.address().port + (old ? '/old' : '/'));
    await page.waitForFunction(() => statusText.textContent.includes('数据更新于') || errorBox.textContent, null,{timeout:6000});
    assert.equal(await page.innerText('#errorBox'), '');
  };
  const snapshot = () => page.evaluate(() => ['totalCost','totalRequests','totalTokens','activeMembers','memberTable','frequencyMeta']
    .map(id => document.getElementById(id).innerText));
  const change = mode => page.evaluate(async mode => {
    const t = performance.now();
    document.getElementById(mode+'ModeButton').click();
    while (!statusText.textContent.includes('数据更新于')) {
      if (errorBox.textContent || performance.now()-t>10000) throw Error(errorBox.textContent || 'timeout');
      await new Promise(requestAnimationFrame);
    }
    return Math.round(performance.now()-t);
  },mode);
  await goto(true);
  const original = await snapshot();
  await goto(false);
  assert.deepEqual(await snapshot(), original);
  assert.equal(original[1],'33,368');
  await page.waitForTimeout(300);
  const point = await page.evaluate(() => {
    const chart = echarts.getInstanceByDom(memberCostChart);
    const [x,y] = chart.convertToPixel({seriesIndex:0}, [0.4,0]);
    return {x,y};
  });
  await page.locator('#memberCostChart').click({position:point});
  assert.match(await page.innerText('#modelChartTitle'), /·/);
  await page.waitForTimeout(250);
  await page.locator('#memberCostChart').click({position:point});
  assert.equal(await page.innerText('#modelChartTitle'),'模型花费构成');
  broken = 'summary/';
  await goto(false);
  assert.deepEqual(await snapshot(), original);
  broken = '';
  let baseline, weekBaseline;
  for (const old of [true,false]) {
    await goto(old);
    assert.equal(await page.locator('#monthFilter option').count(),6);
    const weeks = await page.evaluate(() => echarts.getInstanceByDom(periodSummaryChart)
      .getOption().series[0].data.map(x=>Number(x.value ?? x).toFixed(6)));
    if (old) weekBaseline = weeks;
    else assert.deepEqual(weeks, weekBaseline);
    const first = await change('year');
    const result = await snapshot();
    assert.equal(result[1],'151,729');
    if (old) baseline = result;
    else assert.deepEqual(result,baseline);
    requests = [];
    const times = [];
    for(let i=0;i<3;i++) times.push([await change('month'),await change('year')]);
    console.log({old,first,times,requests:requests.length});
    if (!old) assert.equal(requests.length,0);
  }
  const poll = () => page.evaluate(() => window.timers.at(-1)());
  await poll();
  assert.deepEqual(requests,['data/index.json']);
  override = JSON.parse(fs.readFileSync(root+'/index.json'));
  override.months.at(-1).summaryHash += 'x';
  requests=[];
  await poll();
  assert.deepEqual(requests,['data/index.json','data/summary/2026/2026-12.json']);
  broken = '2026-12.';
  override.months.at(-1).summaryHash += 'x';
  await poll();
  assert.ok(await page.innerText('#errorBox'));
  assert.deepEqual(await snapshot(),baseline);
  broken='';
  await poll();
  assert.equal(await page.innerText('#errorBox'),'');
  await page.selectOption('#memberFilter','Member00');
  await page.selectOption('#modelFilter','Model0');
  assert.equal((await snapshot())[3],'1');
  assert.equal((await snapshot())[1], '2,603');
  assert.equal(await page.isVisible('#quotaSection'),false);
  assert.ok(!requests.includes('data/quotas.json'));
  override.quotas = {enabled:true,baseline:150};
  await poll();
  await page.waitForSelector('#quotaTable tr');
  assert.equal(await page.locator('#quotaTable tr').count(),1);
  assert.equal(await page.locator('.quota-expansion-label').count(),0);
  assert.match(await page.innerText('#quotaTable'), /50.0%/);
  override.quotas.baseline = 200;
  await poll();
  await page.waitForSelector('.quota-expansion-label');
  await page.selectOption('#memberFilter','');
  await page.locator('#quotaToggle').click();
  assert.equal(await page.locator('#quotaTable tr').count(),6);
  assert.equal(await page.locator('#quotaTable tr').filter({hasText:'Extra1'}).locator('.quota-expansion-label').count(),0);
  override.quotas.failed = true;
  await poll();
  await page.waitForSelector('#quotaStatus.warning');
  assert.match(await page.innerText('#quotaStatus'), /刷新失败/);
  override.quotas = {enabled:false};
  requests = [];
  await poll();
  assert.deepEqual(requests,['data/index.json']);
  assert.equal(await page.isVisible('#quotaSection'),false);
  assert.equal(await page.locator('#memberFilter option[value="Extra1"]').count(),0);
  await page.setViewportSize({width:390,height:844});
  await goto(false);
  slow=true;
  await page.evaluate(()=>{yearModeButton.click();monthModeButton.click()});
  await page.waitForTimeout(600);
  assert.equal((await snapshot())[1],'33,368');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  assert.deepEqual(errors,[]);
  console.log('PASS');
}
server.listen(0,'127.0.0.1',async()=>{
  let browser;
  try {
    browser=await chromium.launch({channel:'msedge',headless:true});
    await test(browser);
  } catch(e){ console.error(e); process.exitCode=1; }
  finally {await browser?.close();server.close();}
});
