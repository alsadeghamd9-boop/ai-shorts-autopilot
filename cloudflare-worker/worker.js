/**
 * Shorts Factory worker — free AI image generator + on-demand video runs.
 *
 * Routes (all protected by ?key=<ACCESS_KEY> when the ACCESS_KEY secret is set):
 *
 *   POST /generate        body { "topic": "...", "channel": "Sudan Stories" }
 *                         -> starts the GitHub Actions workflow "Auto Daily Video Upload"
 *                            in QA mode (no_upload=true, custom topic)
 *                         -> { run_id, html_url }
 *
 *   GET  /status?run_id=  -> { run_id, status, conclusion, done, success, html_url, ... }
 *
 *   GET  /video?run_id=   -> the rendered MP4 from the run's `qa-video` artifact
 *                            (reads the artifact zip in memory and extracts the .mp4)
 *
 *   POST / (or /image)    body { "prompt": "...", "width": 1024, "height": 1792 }
 *                         -> { image_base64 }   (same as before — used by the pipeline)
 *
 * Worker secrets / vars:
 *   ACCESS_KEY   (secret)  — shared key for ?key=
 *   GH_PAT       (secret)  — GitHub token with repo + actions (workflow dispatch/read)
 *   GITHUB_REPO  (var)     — "alsadeghamd9-boop/ai-shorts-autopilot"
 *   GITHUB_REF   (var, optional) — branch to run, default "main"
 *
 * Images use Workers AI (binding AI). Errors are returned as non-200 with the
 * original message so the pipeline can spot "4006" (daily free quota used).
 */
const DEFAULT_MODEL = "@cf/black-forest-labs/flux-1-schnell";
const DEFAULT_REPO = "alsadeghamd9-boop/ai-shorts-autopilot";
const WORKFLOW_FILE = "auto_daily_upload.yml";
const ARTIFACT_NAME = "qa-video";

const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-methods": "GET,POST,OPTIONS",
  "access-control-allow-headers": "content-type",
};

function json(data, status = 200) {
  return Response.json(data, { status, headers: CORS });
}
function fail(message, status = 400) {
  return json({ error: message }, status);
}
function keyOk(request, env) {
  if (!env.ACCESS_KEY) return true;
  return new URL(request.url).searchParams.get("key") === env.ACCESS_KEY;
}
function gh(env, path, init = {}) {
  const headers = {
    accept: "application/vnd.github+json",
    "user-agent": "shorts-factory-worker",
    "x-github-api-version": "2022-11-28",
    authorization: `Bearer ${env.GH_PAT}`,
    ...(init.headers || {}),
  };
  return fetch(`https://api.github.com${path}`, { ...init, headers });
}

function toBase64(bytes) {
  let bin = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(bin);
}

// ── Image generation (existing behaviour) ────────────────────────────────────
async function handleImage(request, env) {
  let body;
  try {
    body = await request.json();
  } catch {
    return fail("body must be JSON");
  }
  const prompt = String(body.prompt || "").slice(0, 2048);
  if (!prompt) return fail("prompt is required");

  const model = env.MODEL || DEFAULT_MODEL;
  const input = model.includes("flux-1-schnell")
    ? { prompt, steps: 8 } // schnell: fixed 1024x1024, the pipeline crops to 9:16
    : { prompt, width: body.width || 1024, height: body.height || 1792 };

  try {
    const out = await env.AI.run(model, input);
    let image_base64;
    if (out && typeof out.image === "string") {
      image_base64 = out.image; // flux-1-schnell returns base64 already
    } else {
      // SDXL-style models return a binary PNG stream
      image_base64 = toBase64(new Uint8Array(await new Response(out).arrayBuffer()));
    }
    return json({ image_base64 });
  } catch (err) {
    return json({ error: String(err && err.message ? err.message : err) }, { status: 500 });
  }
}

// ── Trigger a video run ──────────────────────────────────────────────────────
async function handleGenerate(request, env) {
  if (!env.GH_PAT) return fail("GH_PAT secret is not set on the worker", 500);

  let body;
  try {
    body = await request.json();
  } catch {
    return fail("body must be JSON");
  }
  const topic = String(body.topic || "").trim().slice(0, 500);
  const channel = String(body.channel || "Sudan Stories").trim().slice(0, 100) || "Sudan Stories";
  if (!topic) return fail("topic is required");

  const repo = env.GITHUB_REPO || DEFAULT_REPO;
  const ref = env.GITHUB_REF || "main";
  const base = `/repos/${repo}/actions/workflows/${WORKFLOW_FILE}`;

  // Note the newest run before we dispatch, so we can pick the new one.
  let beforeId = 0;
  try {
    const r = await gh(env, `${base}/runs?per_page=1`);
    if (r.ok) {
      const list = await r.json();
      beforeId = (list.workflow_runs && list.workflow_runs[0] && list.workflow_runs[0].id) || 0;
    }
  } catch {
    // non-fatal — worst case we wait a bit longer below
  }

  const dispatch = await gh(env, `${base}/dispatches`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      ref,
      inputs: { channel, topic, no_upload: "true", skip_channels: "" },
    }),
  });
  if (!dispatch.ok) {
    const detail = (await dispatch.text()).slice(0, 400);
    return fail(`GitHub dispatch failed (${dispatch.status}): ${detail}`, 502);
  }

  // GitHub returns 204 with no run id — poll the run list for the new run.
  for (let i = 0; i < 12; i++) {
    await new Promise((resolve) => setTimeout(resolve, 1200));
    const r = await gh(env, `${base}/runs?event=workflow_dispatch&per_page=5`);
    if (!r.ok) continue;
    const list = await r.json();
    const run = (list.workflow_runs || []).find((w) => w.id > beforeId);
    if (run) {
      return json({ run_id: run.id, html_url: run.html_url, channel, topic });
    }
  }
  return fail("Workflow started but the run did not appear in time", 504);
}

// ── Run status ───────────────────────────────────────────────────────────────
async function handleStatus(request, env, url) {
  if (!env.GH_PAT) return fail("GH_PAT secret is not set on the worker", 500);
  const runId = String(url.searchParams.get("run_id") || "").replace(/[^0-9]/g, "");
  if (!runId) return fail("run_id is required");

  const repo = env.GITHUB_REPO || DEFAULT_REPO;
  const r = await gh(env, `/repos/${repo}/actions/runs/${runId}`);
  if (!r.ok) {
    const detail = (await r.text()).slice(0, 300);
    return fail(`GitHub status failed (${r.status}): ${detail}`, r.status === 404 ? 404 : 502);
  }
  const run = await r.json();
  return json({
    run_id: run.id,
    status: run.status,             // queued | in_progress | completed
    conclusion: run.conclusion,     // success | failure | cancelled | null
    done: run.status === "completed",
    success: run.status === "completed" && run.conclusion === "success",
    html_url: run.html_url,
    created_at: run.created_at,
    updated_at: run.updated_at,
  });
}

// ── Minimal ZIP reader (pure JS, no dependencies) ────────────────────────────
async function readZipEntries(buf) {
  const u8 = new Uint8Array(buf);
  const dv = new DataView(buf);

  // Find End Of Central Directory record (scan the tail of the file).
  let eocd = -1;
  const min = Math.max(0, u8.length - 65557);
  for (let i = u8.length - 22; i >= min; i--) {
    if (dv.getUint32(i, true) === 0x06054b50) {
      eocd = i;
      break;
    }
  }
  if (eocd < 0) throw new Error("not a zip file");

  let count = dv.getUint16(eocd + 10, true);
  let cdOffset = dv.getUint32(eocd + 16, true);

  // ZIP64 (large archives) — locate the ZIP64 EOCD record.
  if (count === 0xffff || cdOffset === 0xffffffff) {
    const loc = eocd - 20;
    if (loc >= 0 && dv.getUint32(loc, true) === 0x07064b50) {
      const z64 = Number(dv.getBigUint64(loc + 8, true));
      count = Number(dv.getBigUint64(z64 + 32, true));
      cdOffset = Number(dv.getBigUint64(z64 + 48, true));
    }
  }

  const decoder = new TextDecoder();
  const entries = [];
  let off = cdOffset;
  for (let i = 0; i < count; i++) {
    if (dv.getUint32(off, true) !== 0x02014b50) break;
    const method = dv.getUint16(off + 10, true);
    let compSize = dv.getUint32(off + 20, true);
    const nameLen = dv.getUint16(off + 28, true);
    const extraLen = dv.getUint16(off + 30, true);
    const commentLen = dv.getUint16(off + 32, true);
    let localOff = dv.getUint32(off + 42, true);
    const name = decoder.decode(u8.subarray(off + 46, off + 46 + nameLen));

    // ZIP64 extra field (0x0001): uncompressed, compressed, local header offset
    if (compSize === 0xffffffff || localOff === 0xffffffff) {
      let e = off + 46 + nameLen;
      const eEnd = e + extraLen;
      while (e + 4 <= eEnd) {
        const id = dv.getUint16(e, true);
        const size = dv.getUint16(e + 2, true);
        if (id === 0x0001) {
          let p = e + 4;
          // uncompressed size (8) then compressed size (8) if present
          if (size >= 16) {
            compSize = Number(dv.getBigUint64(p + 8, true));
            p += 16;
          } else {
            compSize = Number(dv.getBigUint64(p, true));
            p += 8;
          }
          if (p + 8 <= e + 4 + size) localOff = Number(dv.getBigUint64(p, true));
          break;
        }
        e += 4 + size;
      }
    }

    entries.push({ name, method, compSize, localOff });
    off += 46 + nameLen + extraLen + commentLen;
  }
  return { entries, dv, u8 };
}

async function extractMp4(buf) {
  const { entries, dv, u8 } = await readZipEntries(buf);
  const mp4s = entries.filter(
    (e) => e.name.toLowerCase().endsWith(".mp4") && !e.name.startsWith("__MACOSX/")
  );
  if (!mp4s.length) throw new Error("no MP4 found in artifact");

  // Prefer the final BGM mix, else the largest MP4.
  const chosen = mp4s.find((e) => /_with_bgm/i.test(e.name)) || mp4s[mp4s.length - 1];

  const lh = chosen.localOff;
  if (dv.getUint32(lh, true) !== 0x04034b50) throw new Error("bad local header in zip");
  const nameLen = dv.getUint16(lh + 26, true);
  const extraLen = dv.getUint16(lh + 28, true);
  const start = lh + 30 + nameLen + extraLen;
  const comp = u8.subarray(start, start + chosen.compSize);

  let data;
  if (chosen.method === 0) {
    data = comp;
  } else if (chosen.method === 8) {
    const stream = new Blob([comp]).stream().pipeThrough(new DecompressionStream("deflate-raw"));
    data = new Uint8Array(await new Response(stream).arrayBuffer());
  } else {
    throw new Error(`unsupported zip compression method ${chosen.method}`);
  }
  if (!data.length) throw new Error("empty video in artifact");
  return { data, name: chosen.name.split("/").pop() || "video.mp4" };
}

// ── Download rendered video ──────────────────────────────────────────────────
async function handleVideo(request, env, url) {
  if (!env.GH_PAT) return fail("GH_PAT secret is not set on the worker", 500);
  const runId = String(url.searchParams.get("run_id") || "").replace(/[^0-9]/g, "");
  if (!runId) return fail("run_id is required");

  const repo = env.GITHUB_REPO || DEFAULT_REPO;
  const r = await gh(env, `/repos/${repo}/actions/runs/${runId}/artifacts?per_page=50`);
  if (!r.ok) {
    const detail = (await r.text()).slice(0, 300);
    return fail(`GitHub artifacts failed (${r.status}): ${detail}`, 502);
  }
  const list = await r.json();
  const artifact = (list.artifacts || []).find(
    (a) => a.name === ARTIFACT_NAME && !a.expired
  );
  if (!artifact) return fail("artifact qa-video not found for this run yet", 404);

  let z = await gh(env, `/repos/${repo}/actions/artifacts/${artifact.id}/zip`, {
    redirect: "manual",
  });
  if (z.status >= 300 && z.status < 400) {
    const loc = z.headers.get("location");
    // Signed storage URL: send it WITHOUT the GitHub token, or it answers 401.
    z = await fetch(loc);
  }
  if (!z.ok) return fail(`artifact download failed (${z.status})`, 502);

  const buf = await z.arrayBuffer();
  let out;
  try {
    out = await extractMp4(buf);
  } catch (err) {
    return fail(`could not read artifact zip: ${String(err && err.message ? err.message : err)}`, 500);
  }

  const download = url.searchParams.get("download") === "1";
  const headers = {
    ...CORS,
    "content-type": "video/mp4",
    "content-length": String(out.data.length),
    "accept-ranges": "none",
    "cache-control": "no-store",
    "content-disposition": `${download ? "attachment" : "inline"}; filename="video.mp4"; filename*=UTF-8''${encodeURIComponent(out.name)}`,
  };
  return new Response(out.data, { status: 200, headers });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";

    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS });
    }

    if (path === "/generate" || path === "/status" || path === "/video") {
      if (!keyOk(request, env)) return fail("unauthorized", 401);
      if (path === "/generate") {
        if (request.method !== "POST") return fail("use POST /generate", 405);
        return handleGenerate(request, env);
      }
      if (request.method !== "GET") return fail(`use GET ${path}`, 405);
      return path === "/status"
        ? handleStatus(request, env, url)
        : handleVideo(request, env, url);
    }

    // Image generation (used by the pipeline): POST / with {prompt,...}
    if (request.method !== "POST") {
      return json({
        ok: true,
        usage: "POST / {prompt,width,height} | POST /generate {topic,channel} | GET /status?run_id= | GET /video?run_id=",
      });
    }
    if (!keyOk(request, env)) return fail("unauthorized", 401);
    if (path !== "/" && path !== "/image") return fail("unknown route", 404);
    return handleImage(request, env);
  },
};
