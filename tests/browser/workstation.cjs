// Drives the workstation in Chromium. Prints one JSON line per step; the Python test reads them.
const crypto = require("node:crypto");
const fs = require("node:fs");
const { chromium, request } = require("playwright");
const [, , base, shots] = process.argv;
const PASSWORD = "correct horse battery";
const steps = [];
let page;
const noise = [];

function check(condition, message) {
  if (!condition) throw new Error(message);
}
async function step(name, run) {
  noise.length = 0;
  try {
    await run();
    check(!noise.length, `browser errors: ${noise.join(" | ")}`);
    steps.push({ name, ok: true });
  } catch (error) {
    steps.push({ name, ok: false, detail: String(error.message).slice(0, 900) });
    if (page) await page.screenshot({ path: `${shots}/failed-${steps.length}.png`, fullPage: true }).catch(() => {});
  }
}
const settled = async () => {
  await page.waitForTimeout(150);
  await page.waitForFunction(() => !document.querySelector(".loading"), null, { timeout: 30000 });
};
const go = async (hash) => {
  await page.evaluate((h) => { location.hash = h; }, hash);
  await settled();
};
const card = (title) => page.locator("section.card", { has: page.locator("h2", { hasText: title }) }).first();
const PAGES = ["dashboard", "markets", "markets/RELIANCE.NS", "charts", "trade", "brokers", "portfolio", "risk", "lab", "agents", "assistant", "council", "news", "screenshot", "alerts", "system", "companion", "settings"];

(async () => {
  // The pretend microphone of Chromium makes a tone, so the level meter has something to measure.
  const browser = await chromium.launch({ args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"] });
  const context = await browser.newContext({ viewport: { width: 1366, height: 900 } });
  page = await context.newPage();
  page.setDefaultTimeout(15000);
  page.on("console", (m) => { if (m.type() === "error" && !/status of 4\d\d/.test(m.text())) noise.push(m.text()); });
  page.on("pageerror", (e) => noise.push(e.message));
  page.on("response", (r) => { if (r.status() >= 500) noise.push(`${r.status()} ${r.url()}`); });

  await step("a weak password is refused and a good one opens the workstation", async () => {
    await page.goto(base);
    await page.fill("input[type=email]", "browser@example.test");
    await page.fill("input[type=password]", "password12345");
    await page.click("button[type=submit]");
    await page.waitForSelector(".notice.bad");
    await page.fill("input[type=password]", PASSWORD);
    await page.click("button[type=submit]");
    await page.waitForSelector(".shell");
    await settled();
    check(await page.locator("h1").innerText() === "Mission control", "mission control did not open");
  });

  const available = await page.locator(".side nav a").evaluateAll((links) => links.map((a) => a.getAttribute("href").slice(2)));
  const pages = PAGES.filter((p) => available.includes(p.split("/")[0]));
  await step("every page of the menu is tested here", async () => {
    const left = available.filter((id) => !pages.some((p) => p.split("/")[0] === id));
    check(!left.length, `not tested: ${left}`);
  });
  for (const name of pages) {
    await step(`page ${name} loads without errors`, async () => {
      await go(`#/${name}`);
      check(await page.locator("main h1").count() === 1, "the page has no heading");
      check(!(await page.locator("main > .notice.bad").count()), await page.locator("main").innerText());
      await page.screenshot({ path: `${shots}/${name.replace("/", "-")}.png`, fullPage: true });
    });
  }

  await step("cards say whether they hold market data, account figures, or model text", async () => {
    for (const [hash, label] of [["#/dashboard", "Market data"], ["#/dashboard", "Your account"], ["#/trade", "Your account"]]) {
      await go(hash);
      check(await page.locator("section.card > header .chip", { hasText: label }).count() > 0, `${hash} has no "${label}" label`);
    }
  });

  await step("an order without a stop is refused with a reason", async () => {
    await go("#/markets/RELIANCE.NS");
    const form = card("New order");
    await form.getByLabel("Quantity").fill("900");
    await form.getByRole("button", { name: "Check risk and cost" }).click();
    await form.locator(".notice.bad li").first().waitFor();
    check(await form.getByRole("button", { name: "Place paper order" }).count() === 0, "a refused order can be placed");
  });

  await step("a checked order is placed once, shown, and closed", async () => {
    const form = card("New order");
    await form.getByLabel("Quantity").fill("10");
    await form.getByLabel("Stop loss").fill("970");
    await form.getByRole("button", { name: "Check risk and cost" }).click();
    await form.locator(".notice.good").waitFor();
    check(/₹11\.88/.test(await form.innerText()), "the charges are not shown");
    await form.getByRole("button", { name: "Place paper order" }).dblclick();
    await page.locator("#toasts > div").first().waitFor();
    await go("#/trade");
    const open = card("Open positions");
    check(await open.locator("tbody tr").count() === 1, "there should be exactly one position");
    check(/Long 10/.test(await open.innerText()), "the position is not described");
    await open.getByRole("button", { name: "Close" }).click();
    await open.locator(".empty").waitFor();
    // The page refreshes the records after the positions.
    await card("Records").locator("tbody tr", { hasText: "Closed" }).waitFor({ timeout: 10000 }).catch(() => { throw new Error("the closed trade is not in the records"); });
  });

  await step("the emergency stop asks first and then blocks orders", async () => {
    await page.getByRole("button", { name: "Emergency stop" }).click();
    await page.locator("dialog").getByRole("button", { name: "Stop now" }).click();
    await page.locator(".notice.bad", { hasText: "Emergency stop is on" }).waitFor();
    // Stopping took one click. Going on again asks who is there.
    await page.getByRole("button", { name: "Emergency stop is on" }).click();
    await page.locator("dialog").getByLabel("Your password").fill("not the password");
    await page.locator("dialog").getByRole("button", { name: "Turn the stop off" }).click();
    await page.locator("dialog .notice.bad").waitFor();
    await page.locator("dialog").getByLabel("Your password").fill(PASSWORD);
    await page.locator("dialog").getByRole("button", { name: "Turn the stop off" }).click();
    await page.locator(".notice.bad", { hasText: "Emergency stop is on" }).waitFor({ state: "detached" });
  });

  await step("text from a person is shown as text and never runs", async () => {
    await page.getByRole("button", { name: "Notes" }).click();
    const text = "<img src=x onerror=\"window.hacked=1\"><script>window.hacked=1</script>";
    await page.getByLabel("New note").fill(text);
    await page.getByRole("button", { name: "Save note" }).click();
    await card("Records").getByText(text).waitFor();
    check(await page.evaluate(() => window.hacked === undefined), "the note ran as code");
  });

  await step("a back-test shows its evidence and its checks", async () => {
    await go("#/lab");
    await page.getByLabel("Bars of history").fill("400");
    await page.getByRole("button", { name: "Run", exact: true }).click();
    await page.locator(".notice strong", { hasText: "Evidence:" }).waitFor({ timeout: 60000 });
    await settled();
    await page.screenshot({ path: `${shots}/lab-result.png`, fullPage: true });
    check(await page.locator("figure.chart svg").count() >= 1, "there is no chart");
    check(await page.locator("table.heat td.chosen").count() === 1, "the map of settings does not show which pair is in use");
  });

  await step("a saved strategy goes into its paper trial and an order can name it", async () => {
    await page.getByRole("button", { name: "Save this strategy" }).click();
    await page.locator("dialog input").first().fill("Browser trend");
    await page.locator("dialog button.primary").click();
    await page.getByRole("button", { name: "Start a paper trial" }).click();
    await page.locator("dialog button.primary", { hasText: "Start the trial" }).click();
    const trial = page.locator("section.card", { hasText: "Paper trial: Browser trend" });
    await trial.getByText("0 of 90 days").waitFor();
    check(await trial.locator(".way li.now").innerText() === "Paper trial", "the way does not show the present stage");
    check(await trial.locator(".list .chip", { hasText: "Open" }).count() === 6, "the six conditions are not listed as open");
    await settled();
    await page.screenshot({ path: `${shots}/lab-trial.png`, fullPage: true });
    await go("#/trade");
    await page.locator(".ticket label.field", { hasText: "Strategy" }).locator("select").selectOption("Browser trend");
    await go("#/lab");
    await page.getByRole("button", { name: "Open the trial" }).click();
    await trial.getByRole("button", { name: "Stop", exact: true }).click();
    await page.locator("dialog button", { hasText: "Stop the trial" }).click();
    await trial.locator(".notice", { hasText: "Stopped" }).waitFor();
  });

  await step("a price range shows how often it held before", async () => {
    await go("#/lab");
    await page.getByRole("button", { name: "Price range" }).click();
    await page.getByLabel("Bars ahead").fill("5");
    await page.getByRole("button", { name: "Run", exact: true }).click();
    await page.getByText("The 9 of 10 range held in").waitFor({ timeout: 60000 });
    check(/\d+ of \d+ earlier periods, \d+%/.test(await page.locator("main").innerText()), "the record on the past is missing");
    await settled();
    await page.screenshot({ path: `${shots}/lab-range.png`, fullPage: true });
  });

  const chart = () => page.locator("canvas.top-layer").first();
  const legend = () => page.locator(".legend-box").first().innerText();
  const painted = () => page.evaluate(() => {
    const canvas = document.querySelector(".pricechart canvas");
    const { data } = canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height);
    let hash = 0;
    let marks = 0;
    for (let i = 0; i < data.length; i += 16) { if (data[i + 3]) marks += 1; hash = (hash * 31 + data[i] + data[i + 1] * 3 + data[i + 2] * 7) | 0; }
    return { hash, marks };
  });

  // Hovering waits until the chart stands still and nothing covers this place, which reading its position does not.
  const SPOT = { position: { x: 300, y: 120 } };
  /** The picture once it differs from these earlier ones. On a slow computer that takes some moments. */
  const redrawn = async (after, ...earlier) => {
    for (let tries = 0; tries < 100; tries += 1) {
      const now = await painted();
      if (!earlier.some((picture) => picture.hash === now.hash)) return now;
      await page.waitForTimeout(50);
    }
    const state = await page.evaluate(([x, y]) => {
      const box = document.querySelector("canvas.top-layer").getBoundingClientRect();
      const under = document.elementFromPoint(box.left + x, box.top + y);
      return { top: Math.round(box.top), scrolled: Math.round(document.scrollingElement.scrollTop), under: under && `${under.tagName}.${under.className}`, loading: Boolean(document.querySelector(".loading")) };
    }, [SPOT.position.x, SPOT.position.y]);
    throw new Error(`the picture did not change after ${after}: ${JSON.stringify({ ...state, marks: earlier.map((p) => p.marks), noise })}`);
  };

  await step("the chart works with the keyboard and has a table", async () => {
    await go("#/markets/RELIANCE.NS");
    await page.waitForFunction(() => /EMA 20/.test(document.querySelector(".legend-box")?.innerText || ""));
    check((await painted()).marks > 2000, "the chart is empty");
    const newest = await legend();
    await chart().focus();
    await page.keyboard.press("ArrowLeft");
    await page.keyboard.press("ArrowLeft");
    check(await legend() !== newest, "the arrow keys do not move to an earlier bar");
    const said = await page.locator(".pricechart [aria-live]").first().innerText();
    check(/open [\d,.]+, high [\d,.]+, low [\d,.]+, close [\d,.]+/.test(said), `the bar is not spoken: ${said}`);
    await page.getByText("View as a table").first().click();
    await page.locator(".pricechart table tbody tr").nth(50).waitFor();
    check(/open/i.test(await page.locator(".pricechart table thead").innerText()), "the table has no prices");
  });

  await step("the chart zooms, moves, and shows every bar again", async () => {
    await go("#/markets/RELIANCE.NS");
    await page.waitForFunction(() => /EMA 20/.test(document.querySelector(".legend-box")?.innerText || ""));
    const seen = [await painted()];
    await chart().hover(SPOT);
    await page.mouse.wheel(0, -600);
    seen.push(await redrawn("turning the wheel", ...seen));
    await chart().hover(SPOT);
    const box = await chart().boundingBox();
    await page.mouse.down();
    await page.mouse.move(box.x + 420, box.y + 140, { steps: 5 });
    await page.mouse.up();
    seen.push(await redrawn("dragging", ...seen));
    await page.getByRole("button", { name: "Show every bar" }).click();
    await redrawn("the button for every bar", ...seen);
  });

  await step("indicators and drawings can be added, and stay after a reload", async () => {
    await page.locator(".menu > summary").click();
    await page.getByLabel("Bollinger bands").check();
    await page.getByLabel("MACD 12, 26, 9").check();
    await page.keyboard.press("Escape");
    check(/Bollinger/.test(await legend()), "the bands are not in the legend");
    const box = await chart().boundingBox();
    const before = await painted();
    await page.getByRole("button", { name: "Trend line" }).click();
    await page.mouse.move(box.x + 80, box.y + 160);
    await page.mouse.down();
    await page.mouse.move(box.x + 330, box.y + 90, { steps: 5 });
    await page.mouse.up();
    await redrawn("drawing a line", before);
    const kept = () => page.evaluate(() => Object.entries(localStorage).filter(([k]) => k.startsWith("drawings:")).map(([, v]) => JSON.parse(v).length));
    check((await kept())[0] === 1, "the drawing was not kept");
    await page.reload();
    await settled();
    await page.waitForFunction(() => /Bollinger/.test(document.querySelector(".legend-box")?.innerText || ""));
    check((await kept())[0] === 1, "the drawing is gone after a reload");
    await page.screenshot({ path: `${shots}/chart.png`, fullPage: true });
    await page.getByRole("button", { name: "Remove the chosen drawing, or all of them" }).click();
    check((await kept()).length === 0, "the drawing cannot be removed");
  });

  await step("several charts sit beside each other and their crosshairs move together", async () => {
    await go("#/charts");
    await page.getByRole("button", { name: "Two charts" }).click();
    for (const [i, symbol] of ["RELIANCE.NS", "TCS.NS"].entries()) {
      const box = page.getByRole("combobox", { name: `Instrument of chart ${i + 1}` });
      await box.fill(symbol);
      await box.press("Enter");
    }
    await page.waitForFunction(() => { const boxes = [...document.querySelectorAll(".legend-box")].map((n) => n.innerText); return boxes.length === 2 && boxes[0].includes("RELIANCE.NS") && boxes[1].includes("TCS.NS"); });
    const second = page.locator(".legend-box").nth(1);
    const before = await second.innerText();
    const box = await chart().boundingBox();
    await page.mouse.move(box.x + 150, box.y + 120);
    await page.waitForTimeout(150);
    check(await second.innerText() !== before, "the second chart does not follow the first");
    await page.screenshot({ path: `${shots}/workspace.png` });
    await page.reload();
    await settled();
    await page.waitForFunction(() => document.querySelectorAll(".legend-box").length === 2 && document.querySelectorAll(".legend-box")[1].innerText.includes("TCS.NS"));
  });

  await step("the frame shows prices, clocks, and the state of the system", async () => {
    await go("#/dashboard");
    await page.locator(".tape a", { hasText: "RELIANCE" }).first().waitFor();
    check(await page.locator(".clocks .clock").count() === 4, "the clocks are missing");
    check(/\d\d:\d\d/.test(await page.locator(".clocks .clock b").first().innerText()), "the clocks do not run");
    check(/v5\.0\.0/.test(await page.locator(".status").innerText()), "the version is not in the status line");
    check(await page.locator(".top .mode").innerText().then((x) => /paper/i.test(x)), "the mode is not shown");
    check(await page.locator(".gauge").count() === 4, "the risk limits are not shown");
  });

  await step("coming back to the page after an hour brings it up to date at once", async () => {
    const asked = [], opened = [];
    const note = (r) => asked.push(new URL(r.url()).pathname.replace("/api/v1", ""));
    const line = (s) => opened.push(s.url());
    page.on("request", note);
    page.on("websocket", line);
    const away = () => page.evaluate(() => {
      const now = Date.now;
      window.isAway = true;
      Object.defineProperty(document, "hidden", { configurable: true, get: () => window.isAway });
      document.dispatchEvent(new Event("visibilitychange"));
      Date.now = () => now.call(Date) + 3600000;
      window.endAway = () => { delete document.hidden; Date.now = now; };
    });
    const back = () => page.evaluate(() => { window.isAway = false; document.dispatchEvent(new Event("visibilitychange")); });
    for (const [hash, needed] of [["#/charts", ["/markets/ohlcv/", "/markets/pulse"]], ["#/news", ["/news"]]]) {
      await go(hash);
      await away();
      asked.length = 0;
      await back();
      await page.waitForTimeout(400);
      for (const path of needed) check(asked.some((a) => a.startsWith(path)), `${hash} did not ask for ${path} at once: ${asked}`);
      await page.evaluate(() => window.endAway());
    }
    // A price connection that says nothing for 45 seconds, as after the computer slept, is opened again.
    await go("#/charts");
    opened.length = 0;
    await away();
    await back();
    for (let i = 0; i < 40 && !opened.length; i += 1) await page.waitForTimeout(250);
    check(opened.some((url) => url.includes("/ws/stream/")), "a silent price connection was not opened again");
    await page.evaluate(() => window.endAway());
    page.off("request", note);
    page.off("websocket", line);
  });

  await step("the size of an order can follow the risk", async () => {
    await go("#/markets/RELIANCE.NS");
    const form = card("New order");
    await form.getByLabel("Stop loss").fill("950");
    await form.getByRole("button", { name: "Size it by risk" }).click();
    await page.waitForFunction(() => Number([...document.querySelectorAll("form.ticket input[type=number]")][0].value) > 0);
    const quantity = Number(await form.getByLabel("Quantity").inputValue());
    // One percent of a million, divided by a distance of about 50 rupees.
    check(quantity > 150 && quantity < 250, `the quantity is ${quantity}`);
  });

  await step("an alert can be made and deleted", async () => {
    await go("#/alerts");
    await page.getByRole("textbox", { name: "Instrument" }).fill("RELIANCE.NS");
    await page.getByLabel("Value").fill("2000");
    await page.getByRole("button", { name: "Create alert" }).click();
    const list = card("Your alerts");
    await list.getByText("RELIANCE.NS").waitFor();
    await list.getByRole("button", { name: "Delete" }).click();
    await list.locator(".empty").waitFor();
  });

  await step("an API key is shown once", async () => {
    await go("#/settings");
    await page.getByRole("button", { name: "Create a key" }).click();
    await page.locator("dialog").getByRole("button", { name: "Create" }).click();
    const key = await page.locator("dialog pre").innerText();
    check(key.startsWith("jrv_"), "no key is shown");
    await page.locator("dialog").getByRole("button", { name: "Done" }).click();
    await settled();
    check(!(await page.locator("main").innerText()).includes(key), "the full key is still on the page");
  });

  await step("the Claude app card gives the connection file and a key that cannot trade", async () => {
    await go("#/settings");
    const claude = card("Use it from the Claude app");
    const [file] = await Promise.all([page.waitForEvent("download"), claude.getByRole("button", { name: "Get the connection file" }).click()]);
    check(file.suggestedFilename() === "apex-quantum.mcpb", `the file is called ${file.suggestedFilename()}`);
    check(fs.statSync(await file.path()).size > 5000, "the file is empty");
    await claude.getByRole("button", { name: "Create its key" }).click();
    check((await page.locator("dialog pre").innerText()).startsWith("jrv_"), "no key is shown");
    await page.locator("dialog").getByRole("button", { name: "Done" }).click();
    const row = card("API keys").locator("tr", { hasText: "Claude app" });
    await row.waitFor();
    check(/Read/.test(await row.innerText()) && !/Demo/i.test(await row.innerText()), `the key can do: ${await row.innerText()}`);
    await page.screenshot({ path: `${shots}/settings.png`, fullPage: true });
  });

  await step("search finds an instrument with the keyboard", async () => {
    await page.keyboard.press("Control+k");
    await page.getByRole("combobox", { name: "Find anything" }).fill("infosys");
    await page.locator("dialog.palette [role=option]", { hasText: "INFY" }).first().waitFor();
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("ArrowUp");
    await page.keyboard.press("Enter");
    await page.waitForFunction(() => /^#\/markets\/INFY/.test(location.hash), null, { timeout: 5000 });
    await settled();
    // The scripted source has no Infosys prices, so the page must say that instead of showing a number.
    check(await page.locator(".notice.bad", { hasText: "No price is available" }).count() === 2, "the missing price is not explained");
    noise.length = 0;
  });

  await step("search opens what was typed even when Enter comes at once", async () => {
    await go("#/dashboard");
    await page.keyboard.press("Control+k");
    await page.keyboard.type("TCS.NS");
    await page.keyboard.press("Enter");
    await page.waitForFunction(() => location.hash === "#/markets/TCS.NS");
    await settled();
  });

  await step("search also finds pages and actions, and passes a question on", async () => {
    await page.getByRole("button", { name: /Find an instrument, page, or action/ }).click();
    await page.getByRole("combobox", { name: "Find anything" }).fill("risk cen");
    await page.locator("dialog.palette [role=option]", { hasText: "Risk center" }).click();
    await page.waitForFunction(() => location.hash === "#/risk");
    await settled();
    await page.keyboard.press("/");
    await page.getByRole("combobox", { name: "Find anything" }).fill("Is the system healthy?");
    await page.locator("dialog.palette [role=option]", { hasText: "Ask JARVIS: Is the system healthy?" }).click();
    await page.waitForFunction(() => location.hash === "#/assistant");
    await page.locator(".talk .said.jarvis h3, .talk .said.jarvis .row").first().waitFor({ timeout: 60000 });
    check((await page.locator(".talk .said.you").innerText()).includes("Is the system healthy?"), "the question did not arrive");
    await page.getByLabel("Your question").fill("What is a stop loss?");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    await page.getByText("A stop loss is a price at which").waitFor({ timeout: 60000 });
    check((await page.locator(".talk .said.you").first().innerText()).includes("What is a stop loss?"), "the newest question is not on top");
  });

  await step("an agent says what it may do, runs, and its health changes", async () => {
    await go("#/agents");
    check((await page.locator("main").innerText()).includes("130 of 130 agents"), "the list of agents is not complete");
    check(await page.locator(".matrix .cells i").count() === 130, "not every agent has a mark in the overview");
    await page.getByLabel("Search agents").fill("trend");
    const row = page.locator("li.agent", { has: page.locator("strong", { hasText: /^Trend$/ }) });
    await row.getByRole("button", { name: "Open and run" }).click();
    const about = await page.locator("dialog").innerText();
    check(/Fixed rules/.test(about) && /Version 1\.0\.0/.test(about) && /does not place, change, or cancel an order/.test(about), `the declaration is not complete: ${about.slice(0, 300)}`);
    await page.locator("dialog").getByRole("button", { name: /^Run on / }).click();
    await settled();
    await page.locator("main .chip", { hasText: "Done" }).first().waitFor();
    await row.locator(".health.answered").waitFor();
    await page.getByLabel("Search agents").fill("");
    await page.locator(".tile", { hasText: "Execution" }).click();
    check(await page.locator("details.division[open]").count() === 1, "a tile did not open its division");
  });

  await step("the council answers, shows its checks, and places nothing", async () => {
    const positions = async () => page.evaluate(async () => (await (await fetch("/api/v1/demo/portfolio")).json()).open_positions_count);
    const before = await positions();
    await go("#/council");
    check(await page.locator(".seats .identity").count() === 4, "there are not four members");
    const seat = (name) => page.locator(".seats .identity", { has: page.locator("h3", { hasText: name }) });
    check((await seat("ULTRON").innerText()).includes("Claude by Anthropic"), "the real product is not named");
    await seat("BUMBLEBEE").getByRole("button", { name: "Add a key" }).click();
    check((await page.locator("dialog").innerText()).includes("APEX_PERPLEXITY_API_KEY=your key"), "the way to add a key is not explained");
    check(await page.locator("dialog input").count() === 0, "the page asks for a key");
    await page.locator("dialog").getByRole("button", { name: "Close" }).click();
    await page.getByLabel("Your question to the council").fill("What speaks for and against Reliance?");
    await page.getByRole("button", { name: "Open a session" }).click();
    await page.locator(".verdict").waitFor({ timeout: 90000 });
    const text = await page.locator("main").innerText();
    check(/not a probability/.test(text), "the count of arguments is not explained");
    check(await page.locator(".voice.ultron .claim.holds").count() === 1 && await page.locator(".voice.ultron .claim.dropped").count() === 1, "the claims were not checked");
    check(/It contains a number that is nowhere in the evidence/.test(text), "the reason for dropping a claim is not shown");
    await page.locator(".voice.ultron .ref").first().click();
    check((await page.locator("dialog").innerText()).includes("Figures"), "the evidence behind a claim cannot be opened");
    await page.locator("dialog").getByRole("button", { name: "Close" }).click();
    check(await positions() === before, "a council session changed the paper account");
    const address = await page.evaluate(() => location.hash);
    await go("#/dashboard");
    await go(address);
    await page.locator(".verdict").waitFor();
  });

  await step("speech fills in a form, asks, is interrupted, and never sends an order", async () => {
    const talking = await browser.newContext({ viewport: { width: 1366, height: 900 }, storageState: await context.storageState(), permissions: ["microphone"] });
    // Stand-ins for the two parts of a browser that need a real service and a loudspeaker. The microphone is Chromium's own pretend one.
    await talking.addInitScript(() => {
      const pretend = window.pretend = { spoken: [], stopped: 0, tracks: [], local: "unavailable", hold: false };
      window.SpeechRecognition = window.webkitSpeechRecognition = class {
        static async available() { return pretend.local; }
        start() { pretend.ear = this; this.results = []; }
        say(text, isFinal = true) { const row = [{ transcript: text }]; row.isFinal = isFinal; this.results = [row]; this.onresult({ results: this.results }); }
        stop() { setTimeout(() => this.onend(), 10); }
        abort() { this.onerror?.({ error: "aborted" }); setTimeout(() => this.onend(), 10); }
      };
      window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
      Object.defineProperty(window, "speechSynthesis", { value: {
        getVoices: () => [{ name: "Pretend voice", lang: "en-IN", localService: true, voiceURI: "pretend" }], addEventListener() {},
        speak(line) { pretend.spoken.push(line.text); line.onstart?.(); if (!pretend.hold) setTimeout(() => line.onend?.(), 5); }, cancel() { pretend.stopped += 1; },
      } });
      const open = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
      navigator.mediaDevices.getUserMedia = async (wish) => { const stream = await open(wish); pretend.tracks.push(...stream.getTracks()); return stream; };
    });
    const tab = await talking.newPage();
    tab.setDefaultTimeout(20000);
    tab.on("pageerror", (e) => noise.push(e.message));
    await tab.goto(base);
    await tab.waitForSelector(".shell");
    const button = tab.getByRole("button", { name: "Talk to JARVIS" });
    const dock = tab.locator(".voice-dock");
    const say = async (text) => {
      await button.hover();
      await tab.mouse.down();
      await tab.locator('.talk-button[data-state="listening"]').waitFor();
      await tab.waitForTimeout(450); // Longer than a tap.
      check(await tab.evaluate(() => window.pretend.tracks.at(-1).readyState) === "live", "the microphone is not on while the button is held");
      await tab.evaluate((t) => window.pretend.ear.say(t), text);
      await tab.mouse.up();
      await tab.waitForFunction(() => window.pretend.tracks.at(-1).readyState === "ended");
    };
    const positions = () => tab.evaluate(async () => (await (await fetch("/api/v1/demo/portfolio")).json()).open_positions_count);
    const before = await positions();

    await button.hover();
    await tab.mouse.down();
    const first = await tab.locator("dialog").innerText();
    await tab.mouse.up();
    check(/service of Google/.test(first) && /never receives or keeps a recording/.test(first), `it is not said where the voice goes: ${first}`);
    check(await tab.evaluate(() => window.pretend.tracks.length) === 0, "the microphone was on before the person agreed");
    await tab.getByRole("button", { name: "Use the microphone" }).click();

    await say("Buy 10 Reliance with a stop at 970");
    await dock.getByLabel("Quantity").waitFor();
    check(await dock.getByLabel("Quantity").inputValue() === "10" && await dock.getByLabel("Stop loss").inputValue() === "970", "the form was not filled in");
    check((await tab.evaluate(() => window.pretend.spoken.join(" "))).includes("Nothing was sent"), "it was not said that nothing was sent");
    check(await positions() === before, "speaking placed an order");

    await tab.evaluate(() => { window.pretend.hold = true; });
    await say("How volatile is Reliance?");
    await tab.locator('.talk-button[data-state="speaking"]').waitFor({ timeout: 60000 });
    check((await dock.innerText()).includes("RELIANCE.NS"), "the answer is not shown");
    const stops = await tab.evaluate(() => window.pretend.stopped);
    await button.hover();
    await tab.mouse.down();
    await tab.locator('.talk-button[data-state="listening"]').waitFor();
    check(await tab.evaluate(() => window.pretend.stopped) > stops, "pressing the button did not interrupt the answer");
    await tab.waitForTimeout(400);
    await tab.evaluate(() => { window.pretend.hold = false; window.pretend.ear.say("Open the risk center"); });
    await tab.mouse.up();
    await tab.waitForFunction(() => location.hash === "#/risk");

    await tab.evaluate(() => { location.hash = "#/settings"; });
    const wake = tab.getByLabel(/Listen for the word/);
    await wake.waitFor();
    check(await wake.isDisabled(), "the wake word can be used although speech goes to a service");
    // The browser is asked only after the person chose it, because this question can end the page of some browsers.
    await tab.evaluate(() => { window.pretend.local = "available"; });
    await tab.getByRole("button", { name: "Recognize speech on this computer instead" }).click();
    await tab.getByText("Your speech stays on this computer").waitFor();
    await tab.getByLabel(/Listen for the word/).check();
    await tab.locator(".talk-button.armed").waitFor();
    check(await tab.evaluate(() => window.pretend.ear.processLocally) === true, "the wake word does not use recognition on this computer");
    await tab.evaluate(() => window.pretend.ear.say("so I said jarvis open charts"));
    await tab.waitForFunction(() => location.hash === "#/charts");
    const read = await tab.evaluate(async () => {
      const { commandOf, speakable } = await import("/web/js/speech.js");
      return [commandOf("sell 1,250 shares of Tata Motors at 912.5 with a stop loss of 940"), commandOf("Should I buy Reliance?"), commandOf("show me the chart of TCS"), commandOf("Stop."), speakable("- RELIANCE.NS fell 1.5% to ₹1,221.40. It holds.\n▼ Leans down.")];
    });
    check(JSON.stringify(read[0]) === JSON.stringify({ do: "draft", side: "SELL", quantity: 1250, name: "Tata Motors", limit: 912.5, stop: 940 }), JSON.stringify(read[0]));
    check(read[1].do === "ask" && read[2].do === "chart" && read[2].name === "TCS" && read[3].do === "stop", JSON.stringify(read));
    check(read[4].join("|") === "RELIANCE fell 1.5 percent to rupees 1,221.40.|It holds.|Leans down.", read[4].join("|"));
    await tab.screenshot({ path: `${shots}/voice.png` });
    await talking.close();
  });

  await step("a desktop companion is allowed by comparing its code, and can be disconnected", async () => {
    const program = await request.newContext({ baseURL: base }); // on this computer, but not a page
    const asked = await (await program.post("/api/v1/companion/pairings", { data: { device: "Living room PC" } })).json();
    await go(`#/companion/${asked.id}`);
    await page.locator(".pair-code", { hasText: asked.code }).waitFor();
    await page.screenshot({ path: `${shots}/companion-allow.png`, fullPage: true });
    await page.getByRole("button", { name: "Allow this companion" }).click();
    await page.getByText("It is connected").waitFor();
    const got = await (await program.post(`/api/v1/companion/pairings/${asked.id}/collect`, { data: { secret: asked.secret } })).json();
    const read = () => program.get("/api/v1/companion/state", { headers: { "X-API-Key": got.api_key } });
    check((await read()).ok(), "the companion's key does not work");
    await go("#/companion");
    await page.getByRole("button", { name: "Working" }).click();
    await page.screenshot({ path: `${shots}/companion.png`, fullPage: true });
    await page.locator("tr", { hasText: "Living room PC" }).getByRole("button", { name: "Disconnect" }).click();
    await page.locator("tr", { hasText: "Living room PC" }).getByText("Revoked").waitFor();
    check((await read()).status() === 401, "the key still works after it was revoked");
    await program.dispose();
  });

  await step("a question is answered, and suggesting an order places nothing", async () => {
    const positions = async () => page.evaluate(async () => (await (await fetch("/api/v1/demo/portfolio")).json()).open_positions_count);
    const before = await positions();
    await go("#/assistant");
    await page.getByRole("button", { name: "Should I buy Reliance?" }).click();
    await page.locator(".talk .said.jarvis h3, .talk .said.jarvis .notice").first().waitFor({ timeout: 60000 });
    const answer = await page.locator(".talk").innerText();
    check(answer.includes("RELIANCE.NS") && answer.includes("Nothing has been placed") || answer.includes("No order suggested"), answer.slice(0, 400));
    check(await page.locator(".talk .chip", { hasText: "Calculated" }).count() > 0, "an answer written by rules is not labelled as calculated");
    check(await page.locator(".talk .chip", { hasText: "Model output" }).count() === 0, "an answer written by rules is labelled as model output");
    check(await positions() === before, "asking a question changed the paper account");
  });

  await step("news can be entered and is weighed for its instrument", async () => {
    await go("#/news/RELIANCE.NS");
    await page.getByRole("button", { name: "Add news or a date" }).click();
    const form = page.locator("dialog");
    await form.getByLabel("Headline or event").fill("Reliance reports record profit <img src=x onerror=alert(1)>");
    await form.getByLabel("Source").fill("a newspaper");
    await form.getByLabel("About").fill("RELIANCE");
    await form.getByRole("button", { name: "Add", exact: true }).click();
    await card("For one instrument").getByText("Good").first().waitFor();
    const latest = await card("Latest").innerText();
    check(latest.includes("<img src=x"), "the headline was not shown as text");
    check(latest.includes("Entered by you"), "a headline of the person is not marked as theirs");
  });

  await step("an official feed is read on request, marked as official, and can be switched off", async () => {
    const entry = () => card("Sources").locator("details", { hasText: "US Federal Reserve: releases" }).first();
    if (!await entry().evaluate((e) => e.open)) await entry().locator("summary").click();
    await entry().getByRole("button", { name: "Read now" }).click();
    const item = card("Latest").locator("li", { hasText: "Federal Reserve issues FOMC statement" }).first();
    await item.waitFor();
    const shown = await item.innerText();
    check(shown.includes("Official release") && shown.includes("High impact"), `the release is not marked: ${shown}`);
    check(!/ignore|onerror|<img/i.test(shown), `foreign markup or an instruction was kept: ${shown}`);
    const leads = new URL(await item.getByRole("link").first().getAttribute("href"));
    check(leads.protocol === "https:" && leads.hostname.endsWith("federalreserve.gov"), `the headline leads to ${leads}`);
    // The test's clock stands in the middle of 2026, before the first date of the calendar. No date is made up for it.
    await card("Official calendar").getByText("No official date in this time.").waitFor();
    if (!await entry().evaluate((e) => e.open)) await entry().locator("summary").click();
    await entry().getByRole("button", { name: "Switch off" }).click();
    await entry().locator("summary .chip", { hasText: "Off" }).waitFor();
  });

  await step("a picture of a chart is found in the real prices, and what was read is drawn over it", async () => {
    await go("#/markets/HDFCBANK.NS");
    await page.waitForFunction(() => /EMA 20/.test(document.querySelector(".legend-box")?.innerText || ""));
    const picture = await page.locator(".pricechart").first().screenshot();
    await go("#/screenshot");
    await page.getByLabel("Chart picture").setInputFiles({ name: "chart.png", mimeType: "image/png", buffer: picture });
    await page.getByText("chart.png", { exact: true }).waitFor();
    await page.getByRole("button", { name: "Read picture" }).click();
    const verdict = page.locator(".verdict");
    await verdict.waitFor({ timeout: 60000 });
    check(/found in the real daily prices of HDFCBANK\.NS/.test(await verdict.innerText()), await verdict.innerText());
    for (const [title, label] of [["What real prices say", "Market data"], ["What the picture shows", "Read from the picture"], ["What it may mean", "Hypothesis"]]) {
      check(await card(title).locator("header .chip", { hasText: label }).count() === 1, `"${title}" does not say what kind of statement it is`);
      check(!/\b(buy|sell)\b/i.test(await card(title).innerText()), `a direction was given: ${await card(title).innerText()}`);
    }
    check(await page.locator(".shot-marks line.alike").count() > 60, "the candles that were read are not drawn");
    await page.locator(".shot").hover({ position: { x: 300, y: 120 } });
    check(/Real close [\d,]+\.\d+/.test(await page.locator(".shot-tip").innerText()), "pointing at a candle does not tell its real close");
    await page.screenshot({ path: `${shots}/picture-read.png` });
    await page.getByRole("button", { name: "Whole picture" }).click();
    await page.locator(".check", { hasText: "Show what was read" }).locator("input").uncheck();
    check(!(await page.locator(".shot-marks").isVisible()), "the drawing cannot be hidden");
  });

  await step("made-up bars are not found, and a drawing is not saved", async () => {
    await go("#/screenshot");
    const picture = await page.evaluate(() => {
      const canvas = document.createElement("canvas");
      canvas.width = 900;
      canvas.height = 500;
      const paint = canvas.getContext("2d");
      paint.fillStyle = "#fff";
      paint.fillRect(0, 0, 900, 500);
      paint.fillStyle = "#000";
      paint.font = "32px sans-serif";
      paint.fillText("RELIANCE 1D", 20, 40);
      for (let i = 0; i < 20; i += 1) {
        paint.fillStyle = i % 3 ? "#0a5" : "#c22";
        paint.fillRect(60 + i * 35, 200 + (i * 7) % 90, 18, 110);
      }
      return canvas.toDataURL("image/png").split(",")[1];
    });
    await page.getByLabel("Chart picture").setInputFiles({ name: "other.png", mimeType: "image/png", buffer: Buffer.from(picture, "base64") });
    await page.getByRole("button", { name: "Read picture" }).click();
    const verdict = page.locator(".verdict");
    await verdict.getByRole("link", { name: "Analyze RELIANCE.NS" }).waitFor({ timeout: 60000 });
    check(/not found in real prices|not compared/i.test(await verdict.innerText()), `made-up bars were found: ${await verdict.innerText()}`);
    const kept = await page.locator("section.card tbody tr").count();
    await page.getByRole("button", { name: "Only draw, without saving" }).click();
    await page.locator("img[alt^='The chart']").waitFor();
    check(await page.locator("section.card tbody tr").count() === kept, "the drawing was saved");
  });

  // A real account at a pretend broker --------------------------------------------------------------------------
  let secret = null;
  const box = () => page.locator("dialog[open]").last();
  /** What an authenticator app shows. The server's clock moves on for each code, because a code works once. */
  const code = async () => {
    const { unix } = await (await page.request.get(`${base}/test/clock`)).json();
    const counter = Buffer.alloc(8);
    counter.writeBigUInt64BE(BigInt(Math.floor(unix / 30)));
    const digest = crypto.createHmac("sha1", secret).update(counter).digest();
    return String((digest.readUInt32BE(digest[19] & 15) & 0x7fffffff) % 1e6).padStart(6, "0");
  };
  const prove = async () => {
    await box().getByLabel("Your password").fill(PASSWORD);
    await box().getByLabel("Code from your authenticator app").fill(await code());
  };
  const sent = async () => (await (await page.request.get(`${base}/test/broker`)).json()).sent;

  await step("an authenticator app is set up from the picture's key", async () => {
    await go("#/settings");
    const second = card("Authenticator app");
    await second.getByRole("button", { name: "Set it up" }).click();
    await box().getByLabel("Your password").fill(PASSWORD);
    await box().getByRole("button", { name: "Continue" }).click();
    await box().locator("svg.squares").waitFor();
    const letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
    const bits = [...(await box().locator("code").innerText()).replace(/\s/g, "")].map((c) => letters.indexOf(c).toString(2).padStart(5, "0")).join("");
    secret = Buffer.from(bits.match(/.{8}/g).map((b) => parseInt(b, 2)));
    await box().getByLabel("The code it shows now").fill("000000");
    await box().getByRole("button", { name: "Finish" }).click();
    await box().locator(".notice.bad").waitFor();
    await box().getByLabel("The code it shows now").fill(await code());
    await box().getByRole("button", { name: "Finish" }).click();
    await second.getByText("In use", { exact: true }).waitFor();
  });

  await step("a real account is connected through the broker's own page and starts read-only", async () => {
    // The broker's sign-in page is played by the test. It sends the person back like the real one.
    await page.route("https://api.upstox.com/**", (route) => {
      const state = new URL(route.request().url()).searchParams.get("state");
      return route.fulfill({ status: 302, headers: { location: `${base}/brokers/callback?code=one-time-code&state=${encodeURIComponent(state)}` } });
    });
    await go("#/brokers");
    await page.getByRole("button", { name: "Connect an account" }).first().click();
    await box().getByRole("button", { name: "Real account" }).click();
    await box().getByLabel("API key").fill("app-key");
    await box().getByLabel("API secret").fill("secret-for-tests-only");
    await box().getByLabel("Your name for it").fill("Family account");
    await prove();
    await box().getByRole("button", { name: "Connect" }).click();
    await box().getByRole("button", { name: "Go there" }).click();
    await page.getByRole("heading", { name: "Signed in to Upstox" }).waitFor();
    check(!page.url().includes("one-time-code"), "the one-time code stays in the address bar");
    await page.getByRole("link", { name: "Open the account" }).click();
    await page.locator(".banner.live_read_only", { hasText: "REAL ACCOUNT, READ ONLY" }).waitFor();
    check(/real\s+read only/i.test(await page.locator(".top .mode").innerText()), "the frame does not say that a real account is connected");
    await go("#/markets/RELIANCE.NS");
    const choice = card("New order").getByLabel("Account");
    await choice.waitFor();
    check(await choice.inputValue() === "", "a new order does not start on the paper account");
    check(await choice.locator("option", { hasText: "read only" }).evaluate((option) => option.disabled), "a read-only account can be chosen for an order");
  });

  await step("real orders open only with limits, a typed sentence, and proof", async () => {
    await go("#/brokers");
    await page.locator("a.account").click();
    await page.getByRole("button", { name: "Allow real orders…" }).click();
    await box().getByLabel("Largest order").fill("20000");
    await box().getByLabel("In total").fill("50000");
    await box().getByLabel("Only these instruments").fill("reliance.ns");
    await box().getByLabel("to show that you mean it").fill("yes");
    await prove();
    await box().getByRole("button", { name: "Allow real orders" }).click();
    await box().locator(".notice.bad", { hasText: "exactly" }).waitFor();
    await box().getByLabel("to show that you mean it").fill("TRADE REAL MONEY");
    await prove();
    await box().getByRole("button", { name: "Allow real orders" }).click();
    await page.locator(".banner.live_trading", { hasText: "REAL MONEY, ORDERS ON" }).waitFor();
    await page.locator(".top .mode.bad").waitFor();
    await page.screenshot({ path: `${shots}/broker-account.png`, fullPage: true });
  });

  await step("a real order shows everything, waits for the person, and leaves once", async () => {
    await go("#/markets/RELIANCE.NS");
    const form = card("New order");
    await form.getByLabel("Account").selectOption({ index: 1 });
    await form.getByLabel("Quantity").fill("10");
    await form.getByLabel("Stop loss").fill("980");
    await form.getByRole("button", { name: "Check risk and cost" }).click();
    await page.locator("dialog.order").waitFor();
    const text = await box().innerText();
    for (const part of ["REAL MONEY, ORDERS ON", "Buy 10 RELIANCE.NS", "Upstox", "Family account", "₹10,051.00", "980.00", "Charges", "Loss at the stop", "The stop-loss is not sent with this order"]) check(text.includes(part), `the sheet does not show “${part}”: ${text}`);
    const send = box().getByRole("button", { name: "Send this real order to Upstox" });
    check(await send.isDisabled(), "the order can be sent before the person said that they looked");
    check(await sent() === 0, "checking an order sent something");
    await box().getByLabel("I have checked this order").check();
    await send.dblclick();
    await box().locator(".chip", { hasText: "Filled" }).waitFor();
    check(await sent() === 1, "the order did not leave exactly once");
    await page.screenshot({ path: `${shots}/broker-order.png` });
  });

  await step("the missing stop is placed as a second order, and can be cancelled", async () => {
    await page.request.get(`${base}/test/broker?policy=open`);
    await box().getByRole("button", { name: "Place the stop-loss" }).click();
    await box().getByText("Sell 10 RELIANCE.NS").waitFor();
    check((await box().innerText()).includes("Makes a position smaller"), "the stop is not described as closing");
    await box().getByLabel("I have checked this order").check();
    await box().getByRole("button", { name: "Send this real order to Upstox" }).click();
    await box().locator(".chip", { hasText: "Open" }).waitFor();
    await box().getByRole("button", { name: "Cancel this order" }).click();
    await box().locator(".chip", { hasText: "Canceled" }).waitFor();
    await box().getByRole("button", { name: "Close", exact: true }).click();
  });

  await step("a refused order says why, with every check", async () => {
    const form = card("New order");
    await form.getByLabel("Quantity").fill("19");
    await form.getByLabel("Stop loss").fill("980");
    const before = await sent();
    await form.getByRole("button", { name: "Check risk and cost" }).click();
    await form.locator(".notice.bad", { hasText: "above the" }).waitFor();
    await form.getByRole("button", { name: "See every check" }).click();
    await box().getByText(/\d+ of \d+ checks failed/).waitFor();
    await box().getByRole("button", { name: "Close", exact: true }).click();
    check(await sent() === before, "a refused order left");
  });

  await step("the emergency stop covers the real account, and the permission can be ended", async () => {
    // The page asks before the stop and is answered after it. It must still show the stop.
    let answer;
    const held = new Promise((resolve) => { answer = resolve; });
    await page.route("**/api/v1/brokers/accounts", async (route) => { const early = await route.fetch(); await held; await route.fulfill({ response: early }); }, { times: 1 });
    const asked = page.waitForRequest("**/api/v1/brokers/accounts");
    await page.evaluate(() => { location.hash = "#/brokers"; });
    await asked;
    await page.getByRole("button", { name: "Emergency stop" }).click();
    await box().getByRole("button", { name: "Stop now" }).click();
    await page.locator("a.account .chip", { hasText: "Stop is on" }).waitFor();
    answer();
    await settled();
    await page.locator("a.account .chip", { hasText: "Stop is on" }).waitFor();
    await page.screenshot({ path: `${shots}/brokers-stopped.png`, fullPage: true });
    // The same stop stands on the System page, with what to do about it.
    await go("#/system");
    const attention = card("Needs attention").locator("li", { hasText: "An emergency stop is on" });
    check(/What to do: .*Brokers page/.test(await attention.innerText()), "the System page does not say what to do about the stop");
    await go("#/brokers");
    await card("Emergency stops").getByRole("button", { name: "Turn off" }).click();
    await prove();
    await box().getByRole("button", { name: "Turn the stop off" }).click();
    await card("Emergency stops").getByText("No stop is on").waitFor();
    await page.locator("a.account").click();
    await page.getByRole("button", { name: "End it now" }).click();
    await page.locator(".banner.live_read_only").waitFor();
    await page.locator(".top .mode.warn").waitFor();
  });

  await step("the System page follows a reference to its steps, and writes a backup", async () => {
    await go("#/system");
    check(await card("This computer").locator('[role="meter"]').count() >= 2, "the state of the computer is missing");
    await card("Audit log").locator("tbody button").first().click();
    const steps = card("Follow a reference");
    await steps.locator("tbody tr", { hasText: "Request" }).waitFor();
    check(/Audit entries: /.test(await steps.innerText()), "the reference does not lead to its audit entries");
    await steps.getByLabel("Reference").fill("nothing-has-this-one");
    await steps.getByRole("button", { name: "Show the steps" }).click();
    await steps.getByText("No step is known under this reference").waitFor();
    await card("This computer").getByRole("button", { name: "Back up now" }).click();
    await page.locator("#toasts", { hasText: "was written" }).waitFor();
    await card("This computer").getByText("just now").waitFor();
    await page.screenshot({ path: `${shots}/system.png`, fullPage: true });
  });
  await step("a looser risk limit asks for proof and keeps its history", async () => {
    await go("#/risk");
    const limits = card("Your limits");
    await limits.getByLabel("Open positions").fill("3");
    await limits.getByRole("button", { name: "Save limits" }).click();
    const kept = card("Earlier versions");
    await kept.locator("tbody tr", { hasText: "Open positions 3" }).waitFor();
    await settled();
    await limits.getByLabel("Open positions").fill("6");
    await limits.getByRole("button", { name: "Save limits" }).click();
    await prove();
    await box().getByRole("button", { name: "Save the limits" }).click();
    await kept.locator("tbody tr .chip.warn", { hasText: "Open positions" }).waitFor();
  });

  await step("no page scrolls sideways on a phone, and the menu opens", async () => {
    await page.setViewportSize({ width: 390, height: 844 });
    for (const name of pages) {
      await go(`#/${name}`);
      const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      check(over <= 0, `${name} is ${over} pixels too wide`);
    }
    await go("#/dashboard");
    const hidden = await card("Watchlist").locator(".table").evaluate((t) => t.scrollWidth - t.clientWidth);
    check(hidden <= 0, `${hidden} pixels of the watchlist, with the age of its prices, are cut off`);
    await page.getByRole("button", { name: "Menu" }).click();
    await page.locator(".side.open").waitFor();
    await page.waitForTimeout(250);
    await page.screenshot({ path: `${shots}/phone-menu.png` });
    await page.locator(".side a", { hasText: "Mission control" }).last().click();
    await settled();
    await page.screenshot({ path: `${shots}/phone.png`, fullPage: true });
    await page.setViewportSize({ width: 1366, height: 900 });
  });

  await step("the colors are kept after a reload", async () => {
    await go("#/settings");
    for (const theme of ["light", "dark"]) {
      await page.getByLabel("Colors").selectOption(theme);
      await page.reload();
      await settled();
      check(await page.evaluate(() => document.documentElement.dataset.theme) === theme, `${theme} was forgotten`);
      await page.screenshot({ path: `${shots}/settings-${theme}.png` });
    }
    await go("#/markets/RELIANCE.NS");
    await page.screenshot({ path: `${shots}/dark.png`, fullPage: true });
  });

  await step("the API reference lists the routes", async () => {
    await page.goto(`${base}/api/docs`);
    await page.getByText("/api/v1/demo/orders", { exact: true }).first().waitFor();
    await page.goto(base);
    await settled();
  });

  await step("the page has no script or style that its own policy would block", async () => {
    const inline = await page.evaluate(() => document.querySelectorAll("script:not([src]), style").length);
    check(inline === 0, `${inline} inline scripts or styles`);
    const kept = await page.evaluate(async () => {
      const names = await caches.keys();
      const urls = [];
      for (const name of names) for (const request of await (await caches.open(name)).keys()) urls.push(request.url);
      return urls;
    });
    check(!kept.some((url) => url.includes("/api/")), `API answers are cached: ${kept.filter((u) => u.includes("/api/"))}`);
  });

  await step("signing out closes the workstation", async () => {
    await page.getByRole("button", { name: "Sign out" }).click();
    await page.waitForSelector(".gate form");
    const answer = await page.evaluate(() => fetch("/api/v1/auth/me").then((r) => r.status));
    check(answer === 401, `the session still works (${answer})`);
    noise.length = 0;
  });

  await browser.close();
  console.log(JSON.stringify(steps));
})().catch((error) => { console.log(JSON.stringify([...steps, { name: "the script ran to its end", ok: false, detail: String(error.stack) }])); process.exit(0); });
