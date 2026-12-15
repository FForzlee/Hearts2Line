// This worker runs only under the desktop host's Windows job.
import { createInterface } from "node:readline";
import { persistent, sessionPage, closeSession, resolveBrowserSettings } from "./hearts2line_sync.mjs";

const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
const commands = input[Symbol.asyncIterator]();
const offline = process.argv[2] === "--self-test";
let context, page;
try {
    if ((await commands.next()).value !== "start") throw Error();
    context = await persistent(resolveBrowserSettings().profile, offline ? "background" : "login");
    page = await sessionPage(context);
    const closed = new Promise(resolve => context.once("close", () => resolve(null)));
    if (offline) {
        await context.route("**/*", route => route.fulfill({contentType: "text/html", body: "<p>Fixture</p>"}));
        await page.goto("https://fixture.test/");
        await page.evaluate(() => localStorage.setItem("fixture", "ok"));
    } else {
        await page.goto("https://weverse.io/hearts2hearts/profile/323e5fb7513e03f04089ed74409c5ba3",
                        { waitUntil: "domcontentloaded", timeout: 30000 });
    }
    console.log("ready");
    const result = await Promise.race([closed, commands.next()]);
    if (result?.value !== "save" || page.isClosed()) throw Error();
    await closeSession(context, page);
    context = null;
    if (offline) {
        context = await persistent(resolveBrowserSettings().profile, "background");
        await context.route("**/*", route => route.fulfill({contentType: "text/html", body: "<p>Fixture</p>"}));
        page = await sessionPage(context);
        await page.goto("https://fixture.test/");
        if (await page.evaluate(() => localStorage.getItem("fixture")) !== "ok") throw Error();
    }
} catch {
    process.exitCode = 1;
} finally {
    if (context) await closeSession(context, page).catch(() => {});
    input.close();
    process.stdin.pause();
}
