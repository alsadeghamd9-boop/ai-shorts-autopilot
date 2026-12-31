# دليل النسخة العربية / السودانية (Sudan Stories)

هذه النسخة تضيف قناة عربية كاملة إلى المصنع: نص عربي من Gemini، صوت عربي مجاني من Edge TTS، كابشن عربي RTL مقروء، عناوين عربية، وصور مصغرة عربية.

## ما أُضيف في الكود

| الملف | التعديل |
|---|---|
| `prompts/Sudan Stories.txt` | برومبت عربي كامل: نص عربي، صور بوصف إنجليزي، أرقام بالكلمات |
| `modules/tts_edge.py` | أصوات عربية مجانية عبر edge-tts: `ar-SA-HamedNeural` (افتراضي)، `ar-SA-ZariyahNeural`، `ar-EG-ShakirNeural`، `ar-EG-SalmaNeural` |
| `modules/captions.py` | للعربية: الكابشن يُرسم كصور شفافة PNG بـ Pillow + arabic_reshaper + python-bidi بخط Amiri، ويُركّب على الفيديو في FFmpeg. هذا يضمن الاتجاه RTL والاتصال الصحيح للحروف على أي نسخة ffmpeg. الإنجليزي يبقى على ASS كما هو |
| `pipeline/scene_processor.py` | يختار مسار الكابشن العربي تلقائياً حسب وجود حروف عربية |
| `modules/video.py` | `render_motion_video` يدعم طبقات كابشن PNG بتوقيتات دقيقة |
| `modules/thumbnail.py` | الصور المصغرة العربية بخط Amiri + تشكيل عربي صحيح |
| `utils/paths.py` + `modules/script_gen.py` | أسماء المجلدات تدعم العناوين العربية (بدل `Untitled_Project`) |
| `assets/fonts/Amiri-Bold.ttf` | خط عربي حر (OFL) |
| `topics.xlsx` | ورقة جديدة `Sudan Stories` فيها 4 مواضيع سودانية `pending` |
| `.github/workflows/auto_daily_upload.yml` | في وضع QA (`no_upload=true`) يُرفع الفيديو كـ Artifact لتحميله من صفحة التشغيل |
| `requirements.txt` | إضافة `av>=14.0,<17` (av 19 يكسر faster-whisper)، و`arabic-reshaper` + `python-bidi` |

الإعدادات العربية موجودة في `config.yaml` (غير مرفوع للمستودع):

```yaml
video:
  caption_font: Amiri
  hook_font: Amiri
  caption_size: 88
  hook_size: 92
  caption_language: ar
channels:
  - name: Sudan Stories
    platforms: [youtube]
    sheet: Sudan Stories
    voice: ar-SA-HamedNeural
    music_mood: epic_history
    priority: true
    motion_graphics: false
```

## الخطوات المطلوبة من صاحب الحساب

### 1) حساب GitHub (مرة واحدة)
1. أنشئ توكن GitHub (Fine-grained): Settings → Developer settings → Personal access tokens → Fine-grained tokens.
   - Repository access: All repositories (أو المستودع الجديد).
   - Permissions: Contents = Read and write، Workflows = Read and write، Administration = Read and write (لإنشاء المستودع).
2. احفظ التوكن في الملف: `~/sudai_pat.txt` (سطر واحد فقط) ثم أخبرني.

### 2) مفتاح Gemini المجاني
1. ادخل بحساب Google الخاص بك إلى: https://aistudio.google.com/apikey
2. اضغط **Create API key** → **Create API key in new project**.
3. انسخ المفتاح (يبدأ بـ `AIza...`) وأرسله ليضاف إلى `config.yaml` ثم إلى سر `CONFIG_YAML_B64`.

### 3) حساب Cloudflare المجاني (صور مجانية)
1. سجّل في https://dash.cloudflare.com/sign-up (بدون بطاقة، بدون دومين).
2. Workers & Pages → Create → Create Worker → سمّه مثلاً `ai-image-worker` → Deploy.
3. Edit code → الصق محتوى `cloudflare-worker/worker.js` → Deploy.
4. Settings → Bindings → Add binding → Workers AI → variable name: `AI` → Save.
5. اختياري لكن مهم: Settings → Variables and Secrets → Add → Secret → الاسم `ACCESS_KEY` وقيمة عشوائية طويلة.
6. انسخ رابط العامل مثل `https://ai-image-worker.NAME.workers.dev` وأرسله مع قيمة `ACCESS_KEY`.
   - الحصة المجانية: 10,000 neurons يومياً (حوالي 40-60 صورة).
   - بديل مجاني احتياطي إذا انتهت الحصة: worker آخر بحساب Cloudflare ثانٍ (نفس الخطوات) ويضاف رابطه في `image_providers`.

### 4) إعداد المستودع وأسماء الأسرار
1. رفع النسخة إلى `github.com/alsadeghamd9-boop/ai-shorts-autopilot` (مستودع عام، لأن دقائق Actions مجانية غير محدودة للعام).
2. الأسرار المطلوبة في Settings → Secrets and variables → Actions (أو في Freebuff → Settings → Project settings → Secrets بنفس الأسماء):
   - `GH_PAT`: توكن GitHub (لا يُشارك في المحادثة؛ يُلغى أي توكن نُشر).
   - `GEMINI_API_KEY`: مفتاح Gemini المجاني (مطلوب للنص).
   - `CLOUDFLARE_WORKER_URL`: رابط العامل كاملاً مع `?key=ACCESS_KEY` (اختياري؛ بدونه يعمل المصنع بصور خلفيات محلية مجانية).
   - `KAGGLE_USERNAME` و`KAGGLE_KEY`: لتحويل المشاهد إلى مقاطع فيديو AI متحركة حقيقية على GPU مجاني (Kaggle T4).
     - بدونهم: المصنع يكمل عادي بصور متحركة (Ken Burns)، والملخص يقول إنه استخدم الصور.
     - خطوات الحصول عليهم: kaggle.com → Settings → API → **Create Legacy API Key** (ينزّل `kaggle.json` فيه `username` و`key`)، ثم ضع القيمتين كسرّين في GitHub. (لازم التحقق من الهاتف مرة واحدة في Kaggle لتفعيل GPU والإنترنت.)
   - `CONFIG_YAML_B64`: اختياري — إن لم يُوجد يستخدم الـworkflow الملف `config.cloud.yaml` ثم يحقن المفاتيح أعلاه.
3. Settings → Actions → General → Workflow permissions → Read and write.

### 5) تجربة كاملة بدون نشر
Repo → Actions → Auto Daily Video Upload → Run workflow:
- channel: `Sudan Stories`
- no_upload: ✅
- بعد الانتهاء حمّل الفيديو من Artifact باسم `qa-video`.

### 6) النشر التلقائي (اختياري لاحقاً)
- YouTube: تحتاج OAuth لنفسك عبر `auth_yt.py` ثم سرّي `YT_CLIENT_SECRETS_B64` و`YT_TOKENS_B64`، وبعدها أزل ✅ من no_upload.
- Instagram/Facebook: تحتاج صفحة فيسبوك + حساب Instagram Business + R2 في Cloudflare.
- لا يتم أي نشر بدون موافقة صاحب الحساب.

## ملاحظات تشغيل
- مقاطع الفيديو: بعد توليد صور المشاهد، الـworkflow يرسل notebook صغير لـKaggle يشغّل نموذج **LTX-Video 2B distilled** (مفتوح المصدر) على GPU مجاني T4، وينتج لكل مشهد مقطع ~4 ثوانٍ متحرك، ثم ffmpeg يركّبه مع نفس الصوت والكابشن العربي. الإعدادات في `video_clips:` داخل `config.cloud.yaml` (الحصة المجانية: ~30 ساعة GPU في الأسبوع).
- الفيديو يستخدم ~10 مشاهد في التحضير الواحد؛ كل مشهد ياخد ~3–5 دقائق على T4. لو Kaggle طابور أو فشل أو خلصت الحصة: المصنع يكمل بالصور المتحركة وما يفشل.
- ملخص التشغيل (صفحة الـrun على GitHub) يوضح: «مقاطع فيديو AI متحركة حقيقية: X/Y مشهد» أو «صور ثابتة متحركة (Ken Burns) — السبب: …».
- الصوت المجاني المستخدم Edge TTS لا يحتاج مفتاحاً.
- عند غياب Cloudflare أو انتهاء حصته المجانية: `pipeline.image_fallback: true` يرسم خلفية سينمائية محلية مختلفة لكل مشهد بدل فشل الفيديو.
- Kokoro لا يدعم العربية؛ لذلك القناة العربية تستخدم Edge TTS مباشرة.
- إذا أضفت مواضيع عربية جديدة: ضعها في ورقة `Sudan Stories` داخل `topics.xlsx` بنفس الأعمدة (`#`, `topic`, `series_name`, `episode_no`, `priority`, `status`).
