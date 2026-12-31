# Cloudflare Worker — الصور + صناعة الفيديو من الصفحة

الـWorker الواحد يعمل حاجتين:

1. **توليد الصور** (زي الأول): `POST / {prompt,width,height}` مع `?key=ACCESS_KEY` → `{image_base64}`.
2. **تشغيل فيديو من الصفحة**:
   - `POST /generate` بـ `{topic, channel}` → يشغّل workflow **Auto Daily Video Upload** بـ `channel` + `topic` + `no_upload=true`، ويرجّع `{run_id, html_url}`.
   - `GET /status?run_id=...` → `{run_id, status, conclusion, done, success, html_url}`.
   - `GET /video?run_id=...` → يقرأ artifact **qa-video** من التشغيل ويرجّع ملف MP4 (يفتح في المتصفح مباشرة). زيد `&download=1` عشان ينزل كملف.

الحماية: `?key=ACCESS_KEY` على كل المسارات (نفس مفتاح الصور).

---

## الأسرار المطلوبة (Secrets)

في Cloudflare: Workers & Pages → الـWorker (`shorts-factory`) → Settings → Variables and Secrets → **Add** → نوع **Secret**:

| الاسم | القيمة | ليه |
|---|---|---|
| `ACCESS_KEY` | مفتاح سري من اختيارك (نفس اللي في `CLOUDFLARE_WORKER_URL` للصور) | حماية `?key=` |
| `GH_PAT` | GitHub token من حسابك، صلاحية **repo + actions (read/write)** | تشغيل الـworkflow وقراءة الـartifact |

المتغيرات العادية موجودة في `wrangler.toml` تحت `[vars]`:

- `GITHUB_REPO = "alsadeghamd9-boop/ai-shorts-autopilot"`
- `GITHUB_REF = "main"`

> `GITHUB_REPO` و`GITHUB_REF` مش أسرار، تقدر تخليهم في الملف أو تضيفهم كـ Text variables في لوحة Cloudflare.

---

## خطوات النشر (من عندك)

من داخل مجلد `cloudflare-worker/`:

```bash
# 1. تسجيل الدخول (إذا ما سجلت قبل)
npx wrangler login

# 2. الأسرار (كل واحد يطلب القيمة ويكتبها مشفّرة)
npx wrangler secret put ACCESS_KEY
npx wrangler secret put GH_PAT

# 3. النشر
npx wrangler deploy
```

ملاحظات:

- اسم الـWorker في `wrangler.toml` هو `shorts-factory`، فينشر على
  `https://shorts-factory.alsadeghamd9.workers.dev` (نفس الرابط الحالي).
- ربط Workers AI (`[ai] binding = "AI"`) يبقى زي ما هو في `wrangler.toml` — مش لازم تعيد تعمل شي.
- لو غيّرت رابط الـWorker، عدّل `WORKER_URL` في أول `index.html`. ولو غيّرت `ACCESS_KEY`، حدّث `WORKER_KEY` في أول `index.html` و`CLOUDFLARE_WORKER_URL` في أسرار GitHub.

---

## خطوات التشغيل من الصفحة

1. افتح `https://alsadeghamd9-boop.github.io/ai-shorts-autopilot/`.
2. في أول `index.html` تأكد من:
   ```js
   const WORKER_URL = "https://shorts-factory.alsadeghamd9.workers.dev";
   const WORKER_KEY = "<ACCESS_KEY>";   // ← ضع المفتاح هنا
   ```
   (المفتاح في صفحة عامة يظهر لأي زائر — لو ما بتحب كده، خليه فاضي وشيل شرط `keyOk` في الـWorker، أو استخدم مفتاح مخصص للصفحة.)
3. اكتب الموضوع في الصندوق (القناة الافتراضية `Sudan Stories`) واضغط **اصنع الفيديو**.
4. تظهر حالة "جاري التحضير..." ورابط التشغيل على GitHub. الصفحة تسأل `/status` كل 10 ثواني.
5. لما يخلص: يظهر مشغّل الفيديو + زر **تنزيل الفيديو** (من `/video?run_id=...`).

مدة التحضير عادة 5–15 دقيقة (GitHub Actions).

---

## اختبار سريع بـ curl

```bash
# بدء تشغيل
curl -s -X POST "https://shorts-factory.alsadeghamd9.workers.dev/generate?key=ACCESS_KEY" \
  -H "content-type: application/json" \
  -d '{"topic":"مملكة كوش القديمة وأهرامات مروي","channel":"Sudan Stories"}'
# → {"run_id":123456789,"html_url":"...","channel":"Sudan Stories","topic":"..."}

# الحالة
curl -s "https://shorts-factory.alsadeghamd9.workers.dev/status?run_id=123456789&key=ACCESS_KEY"

# تنزيل الفيديو لما يخلص
curl -L -o video.mp4 "https://shorts-factory.alsadeghamd9.workers.dev/video?run_id=123456789&key=ACCESS_KEY"
```

---

## كيف يشتغل الجزء الداخلي (باختصار)

- **`/generate`**: يسجّل آخر run id، يرسل `workflow_dispatch` لـ `auto_daily_upload.yml` بـ inputs: `channel`, `topic`, `no_upload=true`، ثم يسأل قائمة التشغيلات لحد ما يظهر الـrun الجديد ويرجّع `run_id`.
- **`/video`**: يجيب قائمة artifacts للـrun، يلاقي `qa-video`، ينزّل الـzip من GitHub، يفك الـzip جوه الـWorker (بدون مكتبات)، يختار ملف `.mp4` (يفضّل اللي اسمه فيه `_with_bgm`)، ويرجّعه `video/mp4`.
- الـWorker ما ينشر على أي حساب — الـworkflow يشتغل دايماً بـ `no_upload=true`.

## لو حصلت مشكلة

- `401 unauthorized` → `key` في الرابط غلط أو `ACCESS_KEY` مش مضبوط في الـWorker.
- `GH_PAT secret is not set` → ضيف سر `GH_PAT` في إعدادات الـWorker ثم انشر من جديد.
- `GitHub dispatch failed (403/404)` → التوكن ما عنده صلاحية Actions/Contents، أو اسم الـworkflow غلط.
- `artifact qa-video not found` → التشغيل لسه ما اكتمل، أو فشل قبل خطوة رفع الـartifact.
- `could not read artifact zip` أو timeout على `/video` → الـzip كبير؛ جرّب تاني، ولو الخطة المجانية للـWorker وقفت بسبب حد الـCPU، استخدم خطة مدفوعة أو نزّل الـartifact من صفحة الـrun.
