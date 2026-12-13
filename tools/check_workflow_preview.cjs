// Optional local visual checks. Use a recent Playwright with an installed Chromium or Chrome.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const { mkdirSync } = require("node:fs");
const { resolve } = require("node:path");
const { pathToFileURL } = require("node:url");

const url = pathToFileURL(resolve(__dirname, "../docs/ma9-workflow-preview.html")).href;
const folder = process.argv[2] && resolve(process.argv[2]);
if (folder) mkdirSync(folder);

async function exercise(browser, w, h, scale) {
    const name = w + "x" + h + "-" + scale * 100;
    const page = await browser.newPage({
        viewport: {width: Math.floor(w / scale), height: Math.floor(h / scale)},
        deviceScaleFactor: scale, offline: true, locale: "zh-CN"
    });
    const errors = [];
    page.setDefaultTimeout(3000);
    page.on("pageerror", error => errors.push(String(error)));
    page.on("request", request => {
        if (!request.url().startsWith("file:")) errors.push(request.url());
    });
    const choose = text => page.locator("#events button").filter({hasText:text}).first().click();
    const tab = name => page.locator("nav").getByRole("button", {name, exact:true}).click();
    const press = name => page.getByRole("button", {name, exact:true}).click();
    const buttonOn = name => page.getByRole("button", {name, exact:true, pressed:true}).count();
    const changeScope = async () => {
        if (!(await page.locator("details[open]").count())) await page.locator("summary").click();
        await page.getByLabel("跟随多人分区").click();
    };
    async function fit(stage, capture = false) {
        const issues = await page.evaluate(() => {
            const problems = [];
            for (const el of document.querySelectorAll(
                "html,body,#app,header,nav,aside,article,footer,#panel,dialog[open],button,.row,.field,.carRow"
            )) {
                if (!el.clientWidth || el.closest("dialog:not([open])")) continue;
                if (el.scrollWidth > el.clientWidth + 1) problems.push(
                    [el.tagName,el.id,el.className,el.scrollWidth,el.clientWidth]);
            }
            for (const row of document.querySelectorAll("#cars[open] .carRow,footer,.row,.segments,header")) {
                const rects = [...row.children].filter(e => e.clientWidth).map(e => e.getBoundingClientRect());
                for (const [i,a] of rects.entries()) for (const b of rects.slice(i+1)) {
                    if (Math.min(a.right,b.right) > Math.max(a.left,b.left) + 1 &&
                        Math.min(a.bottom,b.bottom) > Math.max(a.top,b.top) + 1) problems.push(row.className);
                }
            }
            const action = document.getElementById("run").getBoundingClientRect();
            if (action.bottom > innerHeight || action.right > innerWidth) problems.push("hidden action");
            return problems;
        });
        assert.deepEqual(issues, [], name+" "+stage+": "+JSON.stringify(issues));
        if (folder && capture) await page.screenshot({path:resolve(folder, name+"-"+stage+".png")});
    }
    await page.goto(url);
    assert.equal(await buttonOn("仅预演"),1);
    await fit("classic",true);
    await press("刷满即停");
    await page.getByLabel("上传奇也停").check();
    assert.match(await page.locator("#summary").innerText(),/34,000.*传奇/);
    await fit("legend");
    await press("编辑车单");
    await fit("editor",true);
    await press("上移 Automobili Pininfarina Battista Edizione Nino Farina");
    await press("上移 Automobili Pininfarina Battista Edizione Nino Farina");
    await press("使用 3 辆车");
    assert.match(await page.locator(".carPreview").innerText(), /优先 Automobili/);
    await fit("long");
    await press("编辑车单");
    await page.getByRole("checkbox", {name:"Zenvo Aurora Agil", exact:true}).uncheck();
    await page.locator("#cars [data-close]").click();
    assert.match(await page.locator(".carPreview").innerText(), /已选 3 辆/);
    await choose("试驾挑战");
    assert.equal(await buttonOn("仅预演"),1);
    await press("刷满即停");
    assert.match(await page.locator("#summary").innerText(),/6,000/);
    assert.equal(await page.getByLabel("上传奇也停").count(),0);
    await fit("trial",true);
    await page.getByLabel("改选可用车中分最高的").check();
    await press("预览流程");
    await press("模拟购买提示");
    assert.match(await page.locator("#guard").innerText(),/未点确认/);
    await press("知道了");
    await press("取消固定");
    await tab("常用");
    assert.equal(await page.locator("#events").getByText("试驾挑战").count(),0);
    await tab("多人");
    await choose("试驾挑战");
    assert.equal(await buttonOn("刷满即停"),1);
    assert(await page.getByLabel("改选可用车中分最高的").isChecked());
    await changeScope();
    await press("按局数");
    await page.getByLabel("最多开赛").selectOption({label:"3 局"});
    await choose("周末对决");
    assert.equal(await buttonOn("仅预演"),1);
    assert(!await page.getByLabel("改选可用车中分最高的").isChecked());
    await changeScope();
    assert.equal(await buttonOn("按局数"),1);
    assert.match(await page.locator("#summary").innerText(),/3 局/);
    assert.match(await page.locator("#panel").innerText(),/3,000/);
    await press("持续运行");
    await fit("weekend",true);
    await choose("试驾挑战");
    assert.equal(await buttonOn("持续运行"),1);
    await changeScope();
    assert.equal(await buttonOn("刷满即停"),1);
    await page.locator("#add").click();
    const copyName = "周日 <b>备用</b> 3 局";
    await page.getByLabel("方案名称").fill(copyName);
    await press("保存方案");
    assert.equal(await page.locator("#title").innerText(),copyName);
    await tab("常用");
    await choose("周日");
    await press("恢复默认");
    assert.equal(await buttonOn("仅预演"),1);
    await tab("多人");
    await choose("试驾挑战");
    assert.equal(await buttonOn("刷满即停"),1);
    await choose("日常多人");
    await fit("daily");
    await choose("继续未完成");
    await press("预览流程");
    assert.match(await page.locator("#steps").innerText(),/剩余/);
    await press("知道了");
    await tab("擂台"); await choose("擂台挑战");
    assert(await page.locator("#run").isDisabled());
    for(const section of ["每日赛事","特赛"]){
        await tab(section);
        assert(await page.locator("#run").isDisabled());
    }
    await tab("我的车库"); await choose("继续识别");
    assert.match(await page.locator("#subtitle").innerText(),/重新采集/);
    await tab("工具与诊断");
    await fit("tools");
    await page.reload();
    assert.equal(await buttonOn("仅预演"),1);
    assert.deepEqual(errors,[]);
    await page.close();
    console.log(name, "ok");
}

(async () => {
    const browser = await chromium.launch({headless:true, channel:process.env.MA9_BROWSER || "chrome"});
    try {
        for (const [w,h] of [[1280,720],[1024,768]]) {
            for (const scale of [1,1.25,1.5]) await exercise(browser,w,h,scale);
        }
    } finally {
        await browser.close();
    }
})().catch(error=>{console.error(error);process.exitCode=1});
