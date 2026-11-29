"use strict";

const fs = require("fs");
const path = require("path");
const mockttp = require("mockttp");

function arg(name) {
    const i = process.argv.indexOf(name);
    return i >= 0 ? process.argv[i + 1] : undefined;
}

const readyPath = arg("--ready");
const capturePath = arg("--capture");
const stopPath = arg("--stop");
if (!readyPath || !capturePath || !stopPath) {
    console.error("Usage: node http_toolkit_proxy_helper.js --ready FILE --capture FILE --stop FILE");
    process.exit(2);
}

const requestById = new Map();
const websocketById = new Map();
const candidates = new Map();
const hostCounts = new Map();
let requestCount = 0;
let responseCount = 0;
let websocketMessages = 0;
let tlsErrors = 0;
let stopping = false;
let server;

function cleanHeaders(headers) {
    const allowed = new Set(["accept", "accept-language", "authorization", "cookie", "origin", "referer", "user-agent"]);
    const result = {};
    if (!headers) return result;
    for (const [key, value] of Object.entries(headers)) {
        const lower = key.toLowerCase();
        if (!allowed.has(lower) || value == null) continue;
        result[key] = Array.isArray(value) ? value.join(", ") : String(value);
    }
    return result;
}

function responseContentType(headers) {
    if (!headers) return "";
    const value = headers["content-type"] || headers["Content-Type"] || "";
    return Array.isArray(value) ? value.join("; ") : String(value);
}

function normalizeEscapes(text) {
    return String(text || "")
        .replace(/\\u002[fF]/g, "/")
        .replace(/\\u0026/g, "&")
        .replace(/\\u003[dD]/g, "=")
        .replace(/\\\//g, "/")
        .replace(/&amp;/gi, "&")
        .replace(/\\x2[fF]/g, "/");
}

function normalizeCandidate(value, baseUrl) {
    let raw = normalizeEscapes(value).trim();
    raw = raw.replace(/^[\"'`]+|[\"'`;,)}\]]+$/g, "");
    if (!raw) return "";
    try {
        if (raw.startsWith("//")) {
            const base = new URL(baseUrl || "https://localhost/");
            raw = `${base.protocol}${raw}`;
        } else if (!/^https?:\/\//i.test(raw)) {
            raw = new URL(raw, baseUrl).href;
        }
        const parsed = new URL(raw);
        if (!/^https?:$/.test(parsed.protocol)) return "";
        parsed.hash = "";
        return parsed.href;
    } catch (_) {
        return "";
    }
}

function addCandidate(value, meta, source, playlistText) {
    const url = normalizeCandidate(value, meta && meta.url);
    if (!url) return;
    const lower = url.toLowerCase();
    if (!lower.includes(".m3u8") && !(playlistText || "").trimStart().startsWith("#EXTM3U")) return;
    const existing = candidates.get(url);
    if (existing) {
        existing.observations += 1;
        if (playlistText && !existing.playlist_text) existing.playlist_text = playlistText;
        if (meta && meta.headers) existing.headers = { ...existing.headers, ...cleanHeaders(meta.headers) };
        return;
    }
    candidates.set(url, {
        url,
        headers: cleanHeaders(meta && meta.headers),
        content_type: meta && meta.contentType ? String(meta.contentType) : "",
        status: meta && Number.isFinite(meta.status) ? meta.status : null,
        playlist_text: playlistText || null,
        source,
        observations: 1
    });
    flushCapture();
}

function extractM3u8Urls(text, baseUrl) {
    const normalized = normalizeEscapes(text);
    const results = new Set();
    const patterns = [
        /https?:\/\/[^\s\"'<>]+?\.m3u8(?:\?[^\s\"'<>]*)?/gi,
        /\/\/[^\s\"'<>]+?\.m3u8(?:\?[^\s\"'<>]*)?/gi,
        /(?:[\"'`])([^\"'`\r\n]+?\.m3u8(?:\?[^\"'`\r\n]*)?)(?:[\"'`])/gi
    ];
    for (const pattern of patterns) {
        let match;
        while ((match = pattern.exec(normalized)) !== null) {
            const value = match[1] || match[0];
            const url = normalizeCandidate(value, baseUrl);
            if (url) results.add(url);
        }
    }
    return [...results];
}

function scanText(text, meta, source) {
    if (!text) return;
    const normalized = normalizeEscapes(text);
    if (normalized.trimStart().startsWith("#EXTM3U") && meta && meta.url) {
        addCandidate(meta.url, meta, `${source}:manifest-body`, normalized);
    }
    for (const url of extractM3u8Urls(normalized, meta && meta.url)) {
        addCandidate(url, meta, `${source}:embedded-url`, null);
    }
}

function countHost(url) {
    try {
        const host = new URL(url).hostname;
        hostCounts.set(host, (hostCounts.get(host) || 0) + 1);
    } catch (_) {}
}

function captureObject() {
    return {
        version: 2,
        requests_seen: requestCount,
        responses_seen: responseCount,
        websocket_messages_seen: websocketMessages,
        tls_errors: tlsErrors,
        hosts: [...hostCounts.entries()].sort((a, b) => b[1] - a[1]).slice(0, 20),
        candidates: [...candidates.values()]
    };
}

function flushCapture() {
    try {
        fs.writeFileSync(capturePath, JSON.stringify(captureObject(), null, 2), "utf8");
    } catch (_) {}
}

async function shutdown(code = 0) {
    if (stopping) return;
    stopping = true;
    flushCapture();
    try { if (server) await server.stop(); } catch (_) {}
    flushCapture();
    process.exit(code);
}

(async () => {
    try {
        const https = await mockttp.generateCACertificate({
            subject: { commonName: "Razorbeam temporary interception CA" }
        });
        const fingerprint = mockttp.generateSPKIFingerprint(https.cert);
        server = mockttp.getLocal({
            https,
            recordTraffic: true,
            maxBodySize: 4 * 1024 * 1024,
            http2: "fallback",
            passthrough: ["unknown-protocol"]
        });

        await server.on("request-initiated", (req) => {
            requestCount += 1;
            const meta = { url: req.url, headers: req.headers || {} };
            requestById.set(req.id, meta);
            countHost(req.url);
            if (String(req.url || "").toLowerCase().includes(".m3u8")) {
                addCandidate(req.url, meta, "request-url", null);
            }
        });

        await server.on("request", (req) => {
            requestById.set(req.id, { url: req.url, headers: req.headers || {} });
        });

        await server.on("response", async (res) => {
            responseCount += 1;
            const req = requestById.get(res.id) || {};
            const contentType = responseContentType(res.headers);
            const meta = {
                url: req.url || "",
                headers: req.headers || {},
                contentType,
                status: res.statusCode
            };
            if (meta.url && (meta.url.toLowerCase().includes(".m3u8") || /mpegurl/i.test(contentType))) {
                let playlistText = null;
                try {
                    const text = await res.body.getText();
                    if (text && text.trimStart().startsWith("#EXTM3U")) playlistText = text;
                } catch (_) {}
                addCandidate(meta.url, meta, "response-url-or-content-type", playlistText);
            }

            const len = res.body && res.body.buffer ? res.body.buffer.length : 0;
            const textLike = /(?:text|json|javascript|xml|mpegurl|urlencoded|html)/i.test(contentType);
            if (len && len <= 4 * 1024 * 1024 && (textLike || len <= 1024 * 1024)) {
                try {
                    const text = await res.body.getText();
                    scanText(text, meta, "response-body");
                } catch (_) {}
            }
            if (responseCount % 25 === 0) flushCapture();
        });

        await server.on("websocket-request", (req) => {
            websocketById.set(req.id, { url: req.url, headers: req.headers || {} });
        });
        const scanWs = (msg, direction) => {
            websocketMessages += 1;
            const meta = websocketById.get(msg.streamId) || {};
            try {
                const buffer = Buffer.from(msg.content || []);
                if (buffer.length <= 1024 * 1024) scanText(buffer.toString("utf8"), meta, `websocket-${direction}`);
            } catch (_) {}
        };
        await server.on("websocket-message-received", (msg) => scanWs(msg, "received"));
        await server.on("websocket-message-sent", (msg) => scanWs(msg, "sent"));
        await server.on("tls-client-error", () => { tlsErrors += 1; });

        await server.forAnyRequest().thenPassThrough();
        await server.forAnyWebSocket().thenPassThrough();
        await server.start();

        fs.writeFileSync(readyPath, JSON.stringify({
            port: server.port,
            ca_spki_fingerprint: fingerprint
        }), "utf8");
        flushCapture();

        const watcher = setInterval(() => {
            if (fs.existsSync(stopPath)) {
                clearInterval(watcher);
                shutdown(0);
            }
        }, 200);
        watcher.unref();

        setTimeout(() => shutdown(0), 90000).unref();
        process.on("SIGINT", () => shutdown(0));
        process.on("SIGTERM", () => shutdown(0));
    } catch (error) {
        try {
            fs.writeFileSync(readyPath, JSON.stringify({ error: String(error && error.stack || error) }), "utf8");
        } catch (_) {}
        console.error(error && error.stack || error);
        await shutdown(1);
    }
})();
