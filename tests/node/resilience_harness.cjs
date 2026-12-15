"use strict";
// Test harness for scripts/trueforge_resilience.cjs, run by tests/test_trueforge_resilience.py as
//   node tests/node/resilience_harness.cjs <scenario> [--no-preload]
// Prints one JSON line with what happened. HTTP scenarios go through TrueForge's own outbound fetch
// (trueforge-core dist/core/util/ssrfGuard.js createOutboundFetch, the model call path) against a local server.

const dns = require("dns");
const http = require("http");
const path = require("path");

const REPO = path.join(__dirname, "..", "..");
const CORE = path.join(REPO, "tools", "trueforge", "node_modules", "@truefoundry", "trueforge-core");
const [scenario, flag] = process.argv.slice(2);
const preload = flag !== "--no-preload";

function out(obj) {
  process.stdout.write(`${JSON.stringify(obj)}\n`);
  process.exitCode = 0;
}

// ------------------------------------------------------------------------------------------- DNS fakes

let dnsCalls = 0;
const fake = { failures: 0, code: "ENOTFOUND", address: "0.0.0.0", installed: false };
function installFakeDns(failures, code, thenAddress) {
  // Only (re)configures the fake: dns.lookup itself is replaced once, before the preload wraps it,
  // exactly as in TrueForge where nothing replaces dns.lookup after start-up.
  Object.assign(fake, { failures: dnsCalls + failures, code, address: thenAddress });
  if (fake.installed) return;
  fake.installed = true;
  const f = (hostname, options, callback) => {
    if (typeof options === "function") callback = options;
    dnsCalls += 1;
    if (dnsCalls <= fake.failures) {
      const err = new Error(`getaddrinfo ${fake.code} ${hostname}`);
      err.code = fake.code;
      setImmediate(() => callback(err));
      return;
    }
    const a = fake.address;
    setImmediate(() => (options && options.all ? callback(null, [{ address: a, family: 4 }]) : callback(null, a, 4)));
  };
  dns.lookup = f;
}

function lookup(host, options) {
  return new Promise((resolve) => {
    dns.lookup(host, options, (err, address, family) => resolve(err ? { error: err.code } : { address, family }));
  });
}

// ------------------------------------------------------------------------------------------ HTTP server

function flakyServer(plan) {
  // plan: list of "drop" | "502" | "200", one per request; the last entry repeats.
  const seen = [];
  const server = http.createServer((req, res) => {
    let body = "";
    req.on("data", (c) => (body += c));
    req.on("end", () => {
      const step = plan[Math.min(seen.length, plan.length - 1)];
      seen.push({ method: req.method, body });
      if (step === "drop") return req.socket.destroy(); // undici: UND_ERR_SOCKET "other side closed"
      res.writeHead(Number(step), { "content-type": "application/json" });
      res.end(JSON.stringify({ ok: step === "200", echo: body }));
    });
  });
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve({ server, seen })));
}

function trueforgeModelFetch() {
  const guard = require(path.join(CORE, "dist", "core", "util", "ssrfGuard.js"));
  guard.configureOutboundUrlGuard({ enabled: true, allowedHosts: ["127.0.0.1", "localhost"], blockedHosts: [] });
  // Model settings as start_trueforge.ps1 sets them (connect 15 s, 5 retries, headers 120 s); not idempotent.
  return guard.createOutboundFetch({
    connectTimeoutMs: 15000,
    headersTimeoutMs: 120000,
    bodyTimeoutMs: 120000,
    maxRetries: 5,
    idempotent: false,
  }).fetch;
}

async function httpScenario(plan, host, signal) {
  const { server, seen } = await flakyServer(plan);
  const fetch = trueforgeModelFetch();
  const url = `http://${host}:${server.address().port}/v1/chat/completions`;
  const body = JSON.stringify({ model: "m", messages: [{ role: "user", content: "hi" }] });
  let result;
  try {
    const r = await fetch(url, { method: "POST", body, headers: { "content-type": "application/json" }, signal });
    result = { status: r.status, json: await r.json() };
  } catch (err) {
    let c = err;
    while (c && !c.code && c.cause) c = c.cause;
    result = { error: typeof c?.code === "string" ? c.code : err.name };
  }
  server.close();
  out({ ...result, requests: seen.length, sameBody: seen.every((s) => s.body === body) });
}

(async () => {
  process.env.ITC_RESILIENCE_BASE_MS = scenario === "http_aborted" ? "1000" : "5";
  // An IP-only retry list: no warm-up lookup of the real gateway uses up the fake DNS answers below.
  process.env.ITC_RETRY_HOSTS = "127.0.0.1";
  switch (scenario) {
    case "dns_retry": {
      installFakeDns(2, "ENOTFOUND", "104.18.10.241");
      if (preload) require(path.join(REPO, "scripts", "trueforge_resilience.cjs"));
      dnsCalls = 0; // ignore the preload's warm-up lookup
      const r = await lookup("model.example.test", {});
      return out({ ...r, calls: dnsCalls });
    }
    case "dns_cache_fallback": {
      installFakeDns(0, "ENOTFOUND", "104.18.10.241");
      if (preload) require(path.join(REPO, "scripts", "trueforge_resilience.cjs"));
      const first = await lookup("model.example.test", { all: true });
      installFakeDns(1000, "EAI_AGAIN", "0.0.0.0");
      dnsCalls = 0;
      const second = await lookup("model.example.test", { all: true });
      return out({ first, second, calls: dnsCalls });
    }
    case "dns_permanent": {
      installFakeDns(1000, "ENOTFOUND", "0.0.0.0");
      if (preload) require(path.join(REPO, "scripts", "trueforge_resilience.cjs"));
      dnsCalls = 0;
      const r = await lookup("never-resolved.example.test", {});
      return out({ ...r, calls: dnsCalls });
    }
    case "dns_localhost": {
      installFakeDns(1, "ENOTFOUND", "127.0.0.1");
      if (preload) require(path.join(REPO, "scripts", "trueforge_resilience.cjs"));
      dnsCalls = 0;
      const r = await lookup("localhost", {});
      return out({ ...r, calls: dnsCalls });
    }
    case "http_dropped_then_ok":
      process.env.ITC_RETRY_HOSTS = "127.0.0.1";
      if (preload) require(path.join(REPO, "scripts", "trueforge_resilience.cjs"));
      return httpScenario(["drop", "drop", "200"], "127.0.0.1");
    case "http_502_then_ok":
      process.env.ITC_RETRY_HOSTS = "127.0.0.1";
      if (preload) require(path.join(REPO, "scripts", "trueforge_resilience.cjs"));
      return httpScenario(["502", "200"], "127.0.0.1");
    case "http_always_dropped":
      process.env.ITC_RETRY_HOSTS = "127.0.0.1";
      if (preload) require(path.join(REPO, "scripts", "trueforge_resilience.cjs"));
      return httpScenario(["drop"], "127.0.0.1");
    case "http_host_not_listed":
      // Default ITC_RETRY_HOSTS (the model gateway only): a local host such as the MCP server is never replayed.
      delete process.env.ITC_RETRY_HOSTS;
      if (preload) require(path.join(REPO, "scripts", "trueforge_resilience.cjs"));
      return httpScenario(["drop", "200"], "127.0.0.1");
    case "http_aborted": {
      process.env.ITC_RETRY_HOSTS = "127.0.0.1";
      if (preload) require(path.join(REPO, "scripts", "trueforge_resilience.cjs"));
      const ac = new AbortController();
      setTimeout(() => ac.abort(), 400);
      return httpScenario(["drop"], "127.0.0.1", ac.signal);
    }
    case "http_dns_blip": {
      // The user's live error: "Cannot connect to API: getaddrinfo ENOTFOUND gateway...". DNS fails twice, then
      // answers; TrueForge's guardedLookup (undici connect.lookup) is the caller.
      const { server, seen } = await flakyServer(["200"]); // listen first: it resolves 127.0.0.1 via dns.lookup
      installFakeDns(2, "ENOTFOUND", "127.0.0.1");
      if (preload) require(path.join(REPO, "scripts", "trueforge_resilience.cjs"));
      dnsCalls = 0;
      const guard = require(path.join(CORE, "dist", "core", "util", "ssrfGuard.js"));
      guard.configureOutboundUrlGuard({ enabled: true, allowedHosts: ["model.example.test"], blockedHosts: [] });
      const fetch = guard.createOutboundFetch({
        connectTimeoutMs: 15000,
        headersTimeoutMs: 120000,
        bodyTimeoutMs: 120000,
        maxRetries: 5,
        idempotent: false,
      }).fetch;
      let result;
      try {
        const r = await fetch(`http://model.example.test:${server.address().port}/v1`, { method: "POST", body: "{}" });
        result = { status: r.status };
        await r.text();
      } catch (err) {
        let c = err;
        while (c && !c.code && c.cause) c = c.cause;
        result = { error: typeof c?.code === "string" ? c.code : err.name };
      }
      server.close();
      return out({ ...result, requests: seen.length, dnsCalls });
    }
    default:
      out({ error: `unknown scenario ${scenario}` });
  }
})().catch((err) => out({ crash: String(err && err.stack) }));
