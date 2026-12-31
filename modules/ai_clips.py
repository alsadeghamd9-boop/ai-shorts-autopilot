"""Real AI motion clips per scene — free, via a Kaggle GPU notebook.

Free plan: Kaggle Notebooks give a free Tesla T4 GPU (about 30 h/week).
This module packs the scene still images + prompts into one small Kaggle
notebook that runs the open-source LTX-Video 2B distilled model
(Apache-2.0, image-to-video), pushes it with the Kaggle CLI, waits for it,
downloads the MP4 clips and returns {scene_no: clip_path}.

Every failure (no Kaggle credentials, quota, download error, model error)
returns no clips, and the pipeline keeps working with the still-image
Ken Burns path. The render result is written to metadata.json
(`video_mode`: ai_clips | mixed | images) so the run summary says which
one was used.

Credentials come only from environment variables (GitHub Actions secrets):
    KAGGLE_USERNAME + KAGGLE_KEY   (legacy API key from kaggle.json)
    or KAGGLE_API_TOKEN            (new KGAT_ token)
"""

import asyncio
import base64
import io
import json
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("pipeline.ai_clips")

# ── Notebook that runs on Kaggle (free GPU) ──────────────────────────────────
# __CONFIG_B64__  : model + render settings (JSON, base64)
# __PAYLOAD_B64__ : {"items": [{"scene_no": 1, "prompt": "...", "image_b64": "..."}]}
KERNEL_SCRIPT = r'''
import base64, json, os, subprocess, sys, traceback
from pathlib import Path


def _pip(*pkgs):
    print("pip install", " ".join(pkgs), flush=True)
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", *pkgs], check=False)


_pip("-U", "diffusers>=0.34", "transformers>=4.44", "accelerate",
     "imageio", "imageio-ffmpeg", "sentencepiece", "safetensors")

WORK = Path("/kaggle/working")
TMP = Path("/kaggle/temp") if Path("/kaggle/temp").is_dir() else WORK
os.environ.setdefault("HF_HOME", str(TMP / "hf"))

import numpy as np
import torch
from PIL import Image
from diffusers import (
    LTXImageToVideoPipeline,
    LTXVideoTransformer3DModel,
    AutoencoderKLLTXVideo,
)
from diffusers.utils import export_to_video
from transformers import T5EncoderModel, T5TokenizerFast

CFG = json.loads(base64.b64decode("__CONFIG_B64__").decode("utf-8"))
PAYLOAD = json.loads(base64.b64decode("__PAYLOAD_B64__").decode("utf-8"))

REPO = CFG.get("model_repo", "Lightricks/LTX-Video")
CKPT = REPO + "/" + CFG.get("checkpoint", "ltxv-2b-0.9.8-distilled.safetensors")
W = int(CFG.get("width", 576))
H = int(CFG.get("height", 1024))
FRAMES = int(CFG.get("frames", 97))
FPS = int(CFG.get("fps", 24))
STEPS = int(CFG.get("steps", 8))
SEED = int(CFG.get("seed", 0))

IN_DIR = WORK / "input"
OUT_DIR = WORK / "clips"
IN_DIR.mkdir(parents=True, exist_ok=True)
OUT_DIR.mkdir(parents=True, exist_ok=True)

for it in PAYLOAD.get("items", []):
    n = int(it["scene_no"])
    (IN_DIR / ("scene_%02d.jpg" % n)).write_bytes(base64.b64decode(it["image_b64"]))
    print("input ready: scene", n, flush=True)


def build_pipe(dtype):
    print("loading model", CKPT, dtype, flush=True)
    transformer = LTXVideoTransformer3DModel.from_single_file(CKPT, torch_dtype=dtype)
    vae = AutoencoderKLLTXVideo.from_single_file(CKPT, torch_dtype=dtype)
    text_encoder = T5EncoderModel.from_pretrained(REPO, subfolder="text_encoder", torch_dtype=dtype)
    tokenizer = T5TokenizerFast.from_pretrained(REPO, subfolder="tokenizer")
    pipe = LTXImageToVideoPipeline.from_pretrained(
        REPO,
        transformer=transformer,
        vae=vae,
        text_encoder=text_encoder,
        tokenizer=tokenizer,
        torch_dtype=dtype,
    )
    try:
        pipe.vae.enable_tiling()
    except Exception:
        traceback.print_exc()
    pipe.enable_model_cpu_offload()
    return pipe


def frames_ok(frames):
    try:
        arr = np.stack([np.asarray(f, dtype=np.float32) for f in frames])
        if arr.size == 0 or not np.isfinite(arr).all():
            return False
        mean = float(arr.mean())
        std = float(arr.std())
        print("frames stats: mean=%.1f std=%.1f" % (mean, std), flush=True)
        return 4.0 < mean < 251.0 and std > 1.5
    except Exception:
        traceback.print_exc()
        return False


def run_one(pipe, image, prompt, seed):
    return pipe(
        image=image,
        prompt=prompt,
        width=W,
        height=H,
        num_frames=FRAMES,
        frame_rate=FPS,
        num_inference_steps=STEPS,
        guidance_scale=1.0,
        decode_timestep=0.05,
        decode_noise_scale=0.025,
        generator=torch.Generator(device="cpu").manual_seed(int(seed)),
        output_type="pil",
    ).frames[0]


dtype = torch.float16
pipe = None
try:
    pipe = build_pipe(dtype)
except Exception:
    traceback.print_exc()
    try:
        del pipe
    except Exception:
        pass
    torch.cuda.empty_cache()
    dtype = torch.bfloat16
    pipe = build_pipe(dtype)

ok = 0
total = len(PAYLOAD.get("items", []))
for it in PAYLOAD.get("items", []):
    n = int(it["scene_no"])
    out_path = OUT_DIR / ("scene_%02d.mp4" % n)
    try:
        image = Image.open(IN_DIR / ("scene_%02d.jpg" % n)).convert("RGB")
        prompt = str(it.get("prompt") or "cinematic scene, slow natural motion")[:300]
        print("generating scene", n, flush=True)
        frames = run_one(pipe, image, prompt, SEED + n)
        if not frames_ok(frames) and dtype == torch.float16:
            print("fp16 output looks broken — retrying this clip in bfloat16", flush=True)
            try:
                del pipe
            except Exception:
                pass
            torch.cuda.empty_cache()
            dtype = torch.bfloat16
            pipe = build_pipe(dtype)
            frames = run_one(pipe, image, prompt, SEED + n)
        if not frames_ok(frames):
            print("CLIP_FAIL scene=%d bad frames" % n, flush=True)
            continue
        export_to_video(frames, str(out_path), fps=FPS)
        print("CLIP_OK scene=%d path=%s" % (n, out_path), flush=True)
        ok += 1
    except Exception as e:
        traceback.print_exc()
        print("CLIP_FAIL scene=%d err=%s" % (n, str(e)[:200]), flush=True)

print("ALL_DONE clips=%d/%d dtype=%s" % (ok, total, dtype), flush=True)
'''


def _kaggle_credentials() -> Optional[dict]:
    user = (os.environ.get("KAGGLE_USERNAME") or "").strip()
    key = (os.environ.get("KAGGLE_KEY") or "").strip()
    token = (os.environ.get("KAGGLE_API_TOKEN") or "").strip()
    if not (user or key or token):
        return None
    return {"username": user, "key": key, "token": token}


def _tail(text: str, n: int = 300) -> str:
    return " ".join((text or "").split())[-n:]


async def _kaggle(args: List[str], env: dict, timeout: float = 300.0) -> Tuple[int, str, str]:
    exe = shutil.which("kaggle") or "kaggle"
    try:
        proc = await asyncio.create_subprocess_exec(
            exe, *args,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError:
        return 127, "", "kaggle CLI not installed (pip install kaggle)"
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except Exception:
            pass
        return 124, "", "kaggle CLI timed out"
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


def _encode_image(path: str, max_side: int = 768) -> str:
    from PIL import Image

    img = Image.open(path).convert("RGB")
    w, h = img.size
    if max(w, h) > max_side:
        scale = max_side / float(max(w, h))
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _write_kernel(kernel_dir: Path, slug: str, username: str, cfg: dict, items: list) -> None:
    kernel_dir.mkdir(parents=True, exist_ok=True)
    model_cfg = {
        "model_repo": cfg.get("model_repo", "Lightricks/LTX-Video"),
        "checkpoint": cfg.get("checkpoint", "ltxv-2b-0.9.8-distilled.safetensors"),
        "width": int(cfg.get("width", 576)),
        "height": int(cfg.get("height", 1024)),
        "frames": int(cfg.get("frames", 97)),
        "fps": int(cfg.get("fps", 24)),
        "steps": int(cfg.get("steps", 8)),
        "seed": int(cfg.get("seed", 0)),
    }
    payload = {"items": items}
    script = KERNEL_SCRIPT.replace(
        "__CONFIG_B64__", base64.b64encode(json.dumps(model_cfg).encode()).decode()
    ).replace(
        "__PAYLOAD_B64__", base64.b64encode(json.dumps(payload).encode()).decode()
    )
    notebook = {
        "cells": [
            {
                "cell_type": "code",
                "execution_count": None,
                "metadata": {},
                "outputs": [],
                "source": script.splitlines(keepends=True),
            }
        ],
        "metadata": {
            "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
            "language_info": {"name": "python"},
        },
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    (kernel_dir / "main.ipynb").write_text(json.dumps(notebook, ensure_ascii=False), encoding="utf-8")
    meta = {
        "id": f"{username}/{slug}",
        "title": slug,
        "code_file": "main.ipynb",
        "language": "python",
        "kernel_type": "notebook",
        "is_private": "true",
        "enable_gpu": "true",
        "enable_internet": "true",
        "machine_shape": "NvidiaTeslaT4",
        "dataset_sources": [],
        "competition_sources": [],
        "kernel_sources": [],
        "model_sources": [],
    }
    (kernel_dir / "kernel-metadata.json").write_text(json.dumps(meta), encoding="utf-8")


def _valid_video(path: Path) -> bool:
    try:
        if path.stat().st_size < 5_000:
            return False
    except OSError:
        return False
    return True


async def generate_clips_via_kaggle(
    items: List[dict], cfg: dict, work_dir: Path
) -> Tuple[Dict[int, str], str]:
    """Push the notebook, wait for it, download the clips.

    Returns ({scene_no: clip_path}, reason). reason == "" means success.
    """
    creds = _kaggle_credentials()
    if not creds:
        return {}, "no_kaggle_credentials"
    if not items:
        return {}, "no_items"

    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    cfg_dir = work_dir / "kaggle_cfg"
    env = os.environ.copy()
    env["KAGGLE_CONFIG_DIR"] = str(cfg_dir)

    username = creds["username"]
    if username and creds["key"]:
        cfg_dir.mkdir(parents=True, exist_ok=True)
        kj = cfg_dir / "kaggle.json"
        kj.write_text(json.dumps({"username": username, "key": creds["key"]}), encoding="utf-8")
        try:
            os.chmod(kj, 0o600)
        except OSError:
            pass
    elif creds["token"]:
        env["KAGGLE_API_TOKEN"] = creds["token"]
    else:
        return {}, "kaggle_key_missing"

    if not username:
        rc, out, err = await _kaggle(["config", "view"], env, timeout=60)
        m = re.search(r"username:\s*(\S+)", out + err)
        if rc == 0 and m:
            username = m.group(1)
        else:
            return {}, "no_kaggle_username"

    slug = re.sub(r"[^a-z0-9-]+", "-", str(cfg.get("kernel_slug", "shorts-factory-clips")).lower()).strip("-")
    slug = slug or "shorts-factory-clips"
    kernel_id = f"{username}/{slug}"

    # 1. Push (push also starts the run)
    kernel_dir = work_dir / "kernel"
    _write_kernel(kernel_dir, slug, username, cfg, items)
    logger.info(f"[clips] pushing Kaggle notebook {kernel_id} ({len(items)} scenes)")
    rc, out, err = await _kaggle(["kernels", "push", "-p", str(kernel_dir)], env, timeout=600)
    if rc != 0:
        reason = f"kaggle_push_failed: {_tail(err or out)}"
        logger.warning(f"[clips] {reason}")
        return {}, reason

    # 2. Poll status
    timeout_min = float(cfg.get("timeout_min", 90))
    poll_sec = float(cfg.get("poll_seconds", 20))
    deadline = asyncio.get_event_loop().time() + timeout_min * 60
    status = ""
    while True:
        rc, out, err = await _kaggle(["kernels", "status", kernel_id], env, timeout=60)
        text = (out + " " + err).strip()
        status = text
        if "COMPLETE" in text:
            break
        if "ERROR" in text or "CANCEL" in text:
            reason = f"kaggle_kernel_failed: {_tail(text)}"
            logger.warning(f"[clips] {reason}")
            return {}, reason
        if asyncio.get_event_loop().time() > deadline:
            reason = f"kaggle_timeout after {timeout_min:g} min (last status: {_tail(text, 120)})"
            logger.warning(f"[clips] {reason}")
            return {}, reason
        await asyncio.sleep(poll_sec)

    # 3. Download outputs
    out_dir = work_dir / "kaggle_out"
    if out_dir.exists():
        shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    rc, out, err = await _kaggle(["kernels", "output", kernel_id, "-p", str(out_dir)], env, timeout=900)
    if rc != 0:
        reason = f"kaggle_output_failed: {_tail(err or out)}"
        logger.warning(f"[clips] {reason}")
        return {}, reason

    clips_dir = work_dir / "clips"
    if clips_dir.exists():
        shutil.rmtree(clips_dir, ignore_errors=True)
    clips_dir.mkdir(parents=True, exist_ok=True)

    clips: Dict[int, str] = {}
    wanted = {int(it["scene_no"]) for it in items}
    for mp4 in out_dir.rglob("*.mp4"):
        m = re.search(r"scene[_-]?(\d+)", mp4.name)
        if not m:
            continue
        n = int(m.group(1))
        if n not in wanted or not _valid_video(mp4):
            continue
        dest = clips_dir / f"scene_{n:02d}.mp4"
        shutil.copy2(mp4, dest)
        clips[n] = str(dest)
    if not clips:
        reason = "kaggle_no_clips_returned"
        logger.warning(f"[clips] {reason}")
        return {}, reason
    logger.info(f"[clips] Kaggle returned {len(clips)}/{len(items)} clips")
    return clips, ""


async def _generate_via_kaggle(items, cfg, work_dir):
    return await generate_clips_via_kaggle(items, cfg, work_dir)


async def prepare_scene_clips(
    scenes: list,
    job_id: str,
    config: dict,
    db,
    paths,
    image_gen,
    channel_name: str = "",
) -> Tuple[Dict[int, str], dict]:
    """Make sure each scene has a still image, then try to turn the stills
    into real motion clips on the free Kaggle GPU.

    Returns ({scene_no: clip_path}, info) where info is
    {"mode": "ai_clips"|"mixed"|"images", "made": int, "total": int, "reason": str}.
    Never raises: any problem just means the still-image path is used.
    """
    from pipeline.scene_processor import ensure_scene_image

    total = len(scenes)
    info = {"mode": "images", "made": 0, "total": total, "reason": ""}
    cfg = config.get("video_clips", {}) or {}
    if not bool(cfg.get("enabled", False)):
        info["reason"] = "video_clips_disabled"
        return {}, info

    clip_paths: Dict[int, str] = {}
    pending = []
    for s in scenes:
        n = s.scene_no
        if db.is_step_done(job_id, n, "clip_v1"):
            p = db.get_step_path(job_id, n, "clip_v1")
            if p and Path(p).is_file():
                clip_paths[n] = p
                continue
        pending.append(s)
    if len(clip_paths) == total and total:
        info.update(mode="ai_clips", made=len(clip_paths), reason="")
        return clip_paths, info
    if not pending:
        info.update(made=len(clip_paths), mode="mixed" if clip_paths else "images")
        return clip_paths, info

    # 1. Still images first (the video model animates these images).
    max_parallel = int(config.get("pipeline", {}).get("max_parallel_scenes", 2))
    sem = asyncio.Semaphore(max(1, max_parallel))

    async def _one_image(scene):
        async with sem:
            try:
                return scene.scene_no, await ensure_scene_image(
                    scene, job_id, config, db, paths, image_gen, channel_name
                )
            except Exception as e:
                logger.warning(f"[clips] scene {scene.scene_no} image failed: {e}")
                return scene.scene_no, None

    images = dict(await asyncio.gather(*[_one_image(s) for s in pending]))

    # 2. Build the clip request (downscaled JPEG + short English prompt)
    items = []
    max_scenes = int(cfg.get("max_scenes", 24))
    for s in pending:
        if len(items) >= max_scenes:
            break
        img_path = images.get(s.scene_no)
        if not img_path or not Path(img_path).is_file():
            continue
        prompt = (str(getattr(s, "image_prompt", "") or getattr(s, "scene_text", "") or "")
                  .replace("\n", " ").strip())
        prompt = (
            (prompt[:220] + ", " if prompt else "")
            + "cinematic realistic footage, natural motion, slow camera movement, no text"
        )
        try:
            b64 = _encode_image(str(img_path))
        except Exception as e:
            logger.warning(f"[clips] scene {s.scene_no} image encode failed: {e}")
            continue
        items.append({"scene_no": int(s.scene_no), "prompt": prompt, "image_b64": b64})

    if not items:
        info["reason"] = "no_scene_images"
        return clip_paths, info

    # 3. Free GPU on Kaggle
    try:
        clips_dir = getattr(paths, "clips", None) or (Path(paths.root) / "clips")
        Path(clips_dir).mkdir(parents=True, exist_ok=True)
        work_dir = Path(tempfile.mkdtemp(prefix="kaggle_clips_", dir=str(Path(paths.root))))
        backend = str(cfg.get("backend", "kaggle")).lower()
        if backend not in ("kaggle", "auto"):
            clips, reason = {}, f"unknown_backend:{backend}"
        else:
            clips, reason = await _generate_via_kaggle(items, cfg, work_dir)
        shutil.rmtree(work_dir, ignore_errors=True)
    except Exception as e:
        logger.warning(f"[clips] clip generation raised: {e}")
        clips, reason = {}, f"exception: {str(e)[:150]}"

    for n, p in clips.items():
        clip_paths[n] = p
        db.mark_step_done(job_id, n, "clip_v1", p)

    made = len(clip_paths)
    if made == 0:
        info.update(mode="images", made=0, reason=reason or "no_clips")
    elif made >= total:
        info.update(mode="ai_clips", made=made, reason="")
    else:
        info.update(mode="mixed", made=made, reason=reason or "partial")
    logger.info(
        f"[clips] result: mode={info['mode']} clips={info['made']}/{total}"
        + (f" reason={info['reason']}" if info["reason"] else "")
    )
    return clip_paths, info
