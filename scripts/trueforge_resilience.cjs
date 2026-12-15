"use strict";
// Network resilience for the pinned TrueForge 0.189.0, preloaded with `node -r` by scripts/start_trueforge.ps1.
// TrueForge itself is not modified. It retries only model *connect timeouts* (and 408/429/503/52x statuses), so
// one failed DNS answer or one dropped gateway connection ends the agent's turn with "[Model Error] Cannot connect
// to API: ..." (outputs/trueforge.log: getaddrinfo ENOTFOUND x32, other side closed x26, ECONNRESET, TLS reset).
//
// What this adds, and why each is safe:
// 1. DNS (all public host names): dns.lookup / dns.promises.lookup failures such as ENOTFOUND or EAI_AGAIN are
//    retried with backoff; if every retry fails, the last good answer for that host (at most MAX_CACHE_AGE_MS old)
//    is used. Nothing has been sent yet, so a retry cannot repeat anything. localhost and IP literals pass through.
// 2. Model HTTP (only hosts in ITC_RETRY_HOSTS, default gateway.truefoundry.ai): when undici.fetch rejects with a
//    transport error, or the gateway answers 502/504/520/524, the request is sent again with backoff, provided its
//    body is replayable (TrueForge buffers it, ssrfGuard.js materializeReplayableOutboundRequest). A model request has
//    no side effects except token cost: tool calls run in the MCP server only after a model reply arrives, so a
//    replayed request can never send an email or post a journal entry twice. The MCP server (127.0.0.1) is never
//    retried by this file.
//
// Where TrueForge's own calls go (so these patches reach them):
//   trueforge-core/dist/core/util/ssrfGuard.js: `var import_node_dns = require("dns")` and
//   `var import_undici = require("undici")`, both called as `(0, import_x.fn)(...)`, i.e. the export is read at
//   call time; guardedLookup -> dns.lookup, assertSafeOutboundUrl -> dns/promises lookup, guardedFetch -> undici.fetch.
//   undici/index.js: `module.exports.fetch = function fetch (...)` (a plain, writable export).

const dns = require("dns");
const dnsPromises = require("dns/promises");
const net = require("net");
const path = require("path");
const util = require("util");

const LOG_PREFIX = "[itc-resilience]";
const BASE_MS = positiveInt(process.env.ITC_RESILIENCE_BASE_MS, 500);
const DNS_RETRIES = positiveInt(process.env.ITC_DNS_RETRIES, 5); // 0.5+1+2+4+8 s = 15.5 s at the default base
const HTTP_RETRIES = positiveInt(process.env.ITC_HTTP_RETRIES, 4); // 1+2+4+8 s = 15 s at the default base
const MAX_CACHE_AGE_MS = 24 * 60 * 60 * 1000;
const RETRY_HOSTS = (process.env.ITC_RETRY_HOSTS || "gateway.truefoundry.ai")
  .split(",")
  .map((h) => h.trim().toLowerCase())
  .filter(Boolean);

const RETRYABLE_DNS_CODES = new Set(["ENOTFOUND", "EAI_AGAIN", "EAI_FAIL", "ETIMEOUT", "ESERVFAIL", "ECONNREFUSED"]);
// UND_ERR_CONNECT_TIMEOUT is left to TrueForge's own retry loop (MODEL_HTTP_MAX_RETRIES) so the two never multiply.
const RETRYABLE_FETCH_CODES = new Set([
  "UND_ERR_SOCKET", // "other side closed"
  "UND_ERR_HEADERS_TIMEOUT",
  "UND_ERR_CLOSED",
  "ECONNRESET", // includes "Client network socket disconnected before secure TLS connection was established"
  "ECONNREFUSED",
  "EPIPE",
  "ETIMEDOUT",
  "ENETUNREACH",
  "ENETDOWN",
  "EHOSTUNREACH",
  "ENOTFOUND",
  "EAI_AGAIN",
]);
const RETRYABLE_STATUSES = new Set([502, 504, 520, 524]);

function positiveInt(raw, fallback) {
  const n = Number.parseInt(raw ?? "", 10);
  return Number.isFinite(n) && n >= 0 ? n : fallback;
}

function log(message) {
  process.stderr.write(`${new Date().toISOString()} ${LOG_PREFIX} ${message}\n`);
}

function delayFor(attempt) {
  const jitter = 1 + (Math.random() - 0.5) * 0.2;
  return Math.round(BASE_MS * 2 ** attempt * jitter);
}

function errorCode(error) {
  let current = error;
  for (let depth = 0; depth < 6 && current != null; depth += 1) {
    if (typeof current === "object" && typeof current.code === "string") return current.code;
    current = current instanceof Error ? current.cause : undefined;
  }
  return undefined;
}

function isLocalName(host) {
  const h = String(host || "").toLowerCase();
  return h === "" || h === "localhost" || h.endsWith(".localhost") || net.isIP(h) !== 0;
}

// ------------------------------------------------------------------------------------------------ 1. DNS

const dnsCache = new Map(); // `${host}|${family}|${all}` -> { at, value: [address, family] | records[] }

function cacheKey(hostname, options) {
  return `${String(hostname).toLowerCase()}|${options.family || 0}|${options.all ? 1 : 0}`;
}

function normaliseOptions(options) {
  if (typeof options === "number") return { family: options };
  return options && typeof options === "object" ? options : {};
}

const originalLookup = dns.lookup;

function resilientLookup(hostname, options, callback) {
  if (typeof options === "function") {
    callback = options;
    options = {};
  }
  const opts = normaliseOptions(options);
  if (typeof callback !== "function" || isLocalName(hostname)) {
    return originalLookup.call(dns, hostname, options, callback);
  }
  const key = cacheKey(hostname, opts);
  let attempt = 0;
  const tryOnce = () => {
    originalLookup.call(dns, hostname, opts, (err, address, family) => {
      if (!err) {
        dnsCache.set(key, { at: Date.now(), value: opts.all ? [address] : [address, family] });
        callback(null, address, family);
        return;
      }
      if (RETRYABLE_DNS_CODES.has(err.code) && attempt < DNS_RETRIES) {
        const wait = delayFor(attempt);
        attempt += 1;
        log(`dns ${hostname}: ${err.code}, retry ${attempt}/${DNS_RETRIES} in ${wait} ms`);
        setTimeout(tryOnce, wait);
        return;
      }
      const cached = dnsCache.get(key);
      if (RETRYABLE_DNS_CODES.has(err.code) && cached && Date.now() - cached.at <= MAX_CACHE_AGE_MS) {
        log(`dns ${hostname}: ${err.code} after ${attempt} retries, using last good answer`);
        callback(null, ...cached.value);
        return;
      }
      callback(err);
    });
  };
  tryOnce();
}

const originalPromiseLookup = dnsPromises.lookup;

async function resilientPromiseLookup(hostname, options) {
  const opts = normaliseOptions(options);
  if (isLocalName(hostname)) return originalPromiseLookup.call(dnsPromises, hostname, options);
  const key = `p|${cacheKey(hostname, opts)}`;
  for (let attempt = 0; ; attempt += 1) {
    try {
      const result = await originalPromiseLookup.call(dnsPromises, hostname, opts);
      dnsCache.set(key, { at: Date.now(), value: result });
      return result;
    } catch (err) {
      if (!RETRYABLE_DNS_CODES.has(err.code)) throw err;
      if (attempt < DNS_RETRIES) {
        const wait = delayFor(attempt);
        log(`dns ${hostname}: ${err.code}, retry ${attempt + 1}/${DNS_RETRIES} in ${wait} ms`);
        await new Promise((resolve) => setTimeout(resolve, wait));
        continue;
      }
      const cached = dnsCache.get(key);
      if (cached && Date.now() - cached.at <= MAX_CACHE_AGE_MS) {
        log(`dns ${hostname}: ${err.code} after ${attempt} retries, using last good answer`);
        return cached.value;
      }
      throw err;
    }
  }
}

// util.promisify(dns.lookup) resolves {address, family} through this symbol; keep that shape, with retries.
resilientLookup[util.promisify.custom] = (hostname, options) => resilientPromiseLookup(hostname, options);
dns.lookup = resilientLookup;
dnsPromises.lookup = resilientPromiseLookup;
if (dns.promises && dns.promises !== dnsPromises) dns.promises.lookup = resilientPromiseLookup;

// ---------------------------------------------------------------------------------------- 2. model HTTP

function hostOf(input) {
  try {
    const url = typeof input === "string" || input instanceof URL ? new URL(String(input)) : new URL(input.url);
    return url.hostname.toLowerCase();
  } catch {
    return "";
  }
}

function replayableBody(body) {
  return (
    body == null ||
    typeof body === "string" ||
    body instanceof ArrayBuffer ||
    ArrayBuffer.isView(body) ||
    body instanceof URLSearchParams ||
    (typeof Blob !== "undefined" && body instanceof Blob)
  );
}

function isAbort(error, signal) {
  if (signal && signal.aborted) return true;
  const code = errorCode(error);
  return (error && error.name === "AbortError") || code === "ABORT_ERR" || code === "UND_ERR_ABORTED";
}

function wait(ms, signal) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(done, ms);
    function done() {
      if (signal) signal.removeEventListener("abort", onAbort);
      resolve();
    }
    function onAbort() {
      clearTimeout(timer);
      reject(signal.reason instanceof Error ? signal.reason : new Error("This operation was aborted"));
    }
    if (signal) {
      if (signal.aborted) return onAbort();
      signal.addEventListener("abort", onAbort, { once: true });
    }
  });
}

function wrapFetch(originalFetch) {
  if (originalFetch.__itcResilient) return originalFetch;
  const wrapped = async function fetch(input, init) {
    const host = hostOf(input);
    const options = init || {};
    const inputIsRequest = typeof input === "object" && input !== null && !(input instanceof URL);
    if (!RETRY_HOSTS.includes(host) || inputIsRequest || !replayableBody(options.body)) {
      return originalFetch.call(this, input, init);
    }
    const signal = options.signal || undefined;
    for (let attempt = 0; ; attempt += 1) {
      let reason;
      try {
        const response = await originalFetch.call(this, input, init);
        if (!RETRYABLE_STATUSES.has(response.status) || attempt >= HTTP_RETRIES) return response;
        reason = `HTTP ${response.status}`;
        if (response.body) response.body.cancel().catch(() => undefined);
      } catch (error) {
        const code = errorCode(error);
        if (isAbort(error, signal) || !RETRYABLE_FETCH_CODES.has(code) || attempt >= HTTP_RETRIES) throw error;
        // A headers timeout already waited MODEL_HTTP_HEADERS_TIMEOUT_MS: retry it once, never stack minutes.
        if (code === "UND_ERR_HEADERS_TIMEOUT" && attempt >= 1) throw error;
        reason = code;
      }
      const ms = delayFor(attempt + 1);
      log(`model http ${host}: ${reason}, retry ${attempt + 1}/${HTTP_RETRIES} in ${ms} ms`);
      await wait(ms, signal);
    }
  };
  wrapped.__itcResilient = true;
  return wrapped;
}

// Patch the undici instance TrueForge resolves (tools/trueforge/node_modules/undici), whatever the cwd.
function patchUndici() {
  const roots = [path.join(__dirname, "..", "tools", "trueforge", "node_modules", "@truefoundry", "trueforge-core")];
  if (process.env.ITC_UNDICI_FROM) roots.unshift(process.env.ITC_UNDICI_FROM);
  for (const root of roots) {
    try {
      const undici = require(require.resolve("undici", { paths: [root] }));
      undici.fetch = wrapFetch(undici.fetch);
      return true;
    } catch {
      // try the next root
    }
  }
  log("undici not found next to trueforge-core: model HTTP retries are OFF (DNS retries still on)");
  return false;
}

const undiciPatched = patchUndici();

// Warm the DNS cache for the model gateway so a later outage can fall back to a known-good answer.
for (const host of RETRY_HOSTS) {
  if (!isLocalName(host)) resilientLookup(host, { all: true }, () => undefined);
}

log(
  `loaded: dns retries=${DNS_RETRIES}, http retries=${HTTP_RETRIES} on [${RETRY_HOSTS.join(", ")}], ` +
    `undici=${undiciPatched ? "patched" : "missing"}`,
);

module.exports = { resilientLookup, resilientPromiseLookup, wrapFetch, dnsCache, RETRY_HOSTS };
