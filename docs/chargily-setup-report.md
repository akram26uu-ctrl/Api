# تقرير إعداد Chargily في ORDIUM

> وُلِّد في 2026-12-05. يشرح ما يحدث بعد وضع `CHARGILY_SECRET_KEY` في `.env.ec2`، ولماذا تطلب المنصة مفتاحاً عاماً ورابط webhook، وما الواجب عمله.

## 1) ماذا يحدث الآن — الخلاصة

- Chargily يعطيك **مفتاحين**: `Public Key` و `Secret Key`. مشروع ORDIUM **لا يستخدم إلا Secret Key فقط**. المفتاح العام (Public) غير مستخدم إطلاقاً في الكود — هو مخصص للدفع من المتصفح عبر Chargily.js، وهذا المشروع يعمل server-to-server. **لا تضعه في أي متغير.**
- المفتاح الذي وضعته صحيح النوع: يبدأ بـ `live_sk_...` وطوله 48 (أي Secret key ✅).
- **لكن هناك خطأ حرج** في `.env.ec2`:
  - `CHARGILY_MODE=production` **غير صالح**. الكود يقبل فقط `test` أو `live` (`api/app/core/config.py:92`).
  - بما أن مفتاحك `live_sk_...`، يجب أن تكون القيمة `CHARGILY_MODE=live` (شرط التطابق في `config.py:172-174`).
  - ⚠️ لو أعدت تشغيل/إنشاء الحاويات بهذه القيمة ستفشل خدمة `api` **وكل العمال** في الإقلاع (`webhook-worker`, `ops-watch`, `risk-model-trainer` تشترك في نفس متغيّرات البيئة `*api-environment` في `compose.ec2.yaml:187,210,233`).
- **الحاوية الحالية لم تُحمّل تعديلك بعد**: شُغّلت في 30 نوفمبر بقيم قديمة (`CHARGILY_MODE=test` ومفتاح قديم)، وملف `.env.ec2` عُدّل اليوم 5 ديسمبر. أي أن المنصة فعلياً ما زالت في وضع Test.
- **المفتاح العام ليس له علاقة بالـ webhook.** Chargily يوقّع كل webhook بنفس **Secret Key** (HMAC-SHA256، هيدر اسمه `signature`)، ولا يوجد "webhook secret" منفصل. هذا مطابق تماماً لما يفعله الكود (`api/app/services/billing/chargily.py:127-132`).
- **رابط الـ webhook المطلوب**:

  ```text
  https://api.ordium.dev/api/v1/billing/chargily/webhook
  ```

  تحقّقنا أنه متاح ويرد `400 Missing signature` على طلب فارغ — وهذا سلوك سليم (الراوت موجود ويطلب التوقيع).

## 2) حالة الإعدادات (تشخيص مباشر)

| المتغير | القيمة الحالية | المطلوب | الحالة |
|---|---|---|---|
| `BILLING_ENABLED` | `true` | `true` | ✅ |
| `CHARGILY_MODE` | `production` | **`live`** | ❌ حرج |
| `CHARGILY_SECRET_KEY` | `live_sk_...` (48) | مفتاح Secret (live) | ✅ |
| `CHARGILY_FEES_ALLOCATION` | `merchant` | `merchant` | ✅ |
| `PUBLIC_WEB_BASE_URL` | `https://www.ordium.dev` | صحيح | ✅ |
| `PUBLIC_API_BASE_URL` | غير موجود بالملف | يُكمله compose كـ `https://api.ordium.dev` | ✅ (لا حاجة لإضافته) |

ملاحظات تقنية:

- قاعدة البيانات جاهزة: جداول `billing_payments` و `credit_lots` موجودة، و Alembic على `d2e3f4a5b6c7 (head)`. **لا حاجة لأي migration.**
- مع `BILLING_ENABLED=true` يجب توفّر `CHARGILY_SECRET_KEY` + `PUBLIC_API_BASE_URL` + `PUBLIC_WEB_BASE_URL` (كلها متوفرة عبر compose).
- للمدفوعات الحقيقية يجب أن يكون حسابك/تطبيقك في Chargily **مُوثّقاً (Verified)**، وإلا صفحة الدفع Live ستظهر غير مُتحقّقة.

## 3) لماذا يطلب منك رابط Webhook، وماذا يعني "Public key"

- **Public key**: يُعرض في Developers Corner للمدفوعات عبر الواجهة الأمامية فقط. لا تستخدمه هنا → تجاهله.
- **رابط Webhook**: Chargily يحتاجه ليُبلّغ سيرفرك بنتيجة الدفع (`checkout.paid` / `checkout.failed` / `checkout.canceled`). الكود:
  - يستقبل `POST /api/v1/billing/chargily/webhook` (`api/app/api/v1/billing.py:104`).
  - يتحقق من هيدر `signature` بـ HMAC-SHA256 على الجسم الخام بمفتاح `CHARGILY_SECRET_KEY`، وإلا يرد `403`.
  - يعالج فقط أحداث `checkout.*` ويتحقق من تطابق المبلغ/العملة/`livemode` قبل منح الخطة أو الرصيد (`api/app/services/billing/service.py:178-227`).
  - الكود يمرّر الرابط تلقائياً في كل عملية دفع عبر `webhook_endpoint` (`service.py:117-118,156`)؛ لكن لوحة Chargily تطلب أيضاً تسجيل رابط عام — استخدم نفس الرابط.

## 4) ما يجب فعله (بالترتيب)

### الخطوة 1 — صحّح الوضع (إلزامي قبل أي إعادة تشغيل)

عدّل في `.env.ec2`:

```ini
CHARGILY_MODE=live
```

(ليس `production`). وتأكد أيضاً:

```ini
BILLING_ENABLED=true
CHARGILY_SECRET_KEY=live_sk_...        # بدون مسافات/علامات تنصيص
PUBLIC_WEB_BASE_URL=https://www.ordium.dev
# اختياري صريح:
PUBLIC_API_BASE_URL=https://api.ordium.dev
```

### الخطوة 2 — سجّل الـ Webhook في لوحة Chargily

Developers Corner → Webhook endpoint ضع:

```text
https://api.ordium.dev/api/v1/billing/chargily/webhook
```

سجّله في وضع **Live** (و Test أيضاً إن كنت ستجرّب). لا يوجد "webhook secret" منفصل — التوقيع بالمفتاح السري نفسه.

### الخطوة 3 — أعد إنشاء الخدمات لتُحمَّل البيئة الجديدة

```bash
cd /home/ordium/Api
docker compose -f compose.ec2.yaml --env-file .env.ec2 up -d api webhook-worker ops-watch
```

أضف `risk-model-trainer` فقط إن كنت تشغّل profile الخاص به. لا تستخدم `--build` — الصورة نفسها كافية. سيحدث توقّف قصير أثناء الإعادة، لذا تحقق من الذاكرة أولاً.

### الخطوة 4 — تحقق بعد الإعادة

```bash
# 1) الوضع الجديد داخل الحاوية
docker inspect ordium-api-1 --format '{{range .Config.Env}}{{println .}}{{end}}' | grep CHARGILY_MODE
# المتوقع: CHARGILY_MODE=live

# 2) صحة الإقلاع
docker compose -f compose.ec2.yaml --env-file .env.ec2 logs api --tail=50

# 3) الراوت متاح (400 = سليم)
curl -sS -o /dev/null -w "%{http_code}\n" -X POST \
  https://api.ordium.dev/api/v1/billing/chargily/webhook \
  -H 'Content-Type: application/json' -d '{}'
```

### الخطوة 5 — اختبار دفع حقيقي (أو Test أولاً)

- جرّب أولاً في وضع Test: مفتاح `test_sk_...` + `CHARGILY_MODE=test`، أكمل دفعة، وتأكد من وصول الـ webhook وتفعيل الخطة.
- ثم انتقل إلى Live: `live_sk_...` + `CHARGILY_MODE=live`، وكرّر.

## 5) أمان

- لا تشارك `CHARGILY_SECRET_KEY` ولا تضعه في الواجهة/المتصفح. الملف `.env.ec2` مُستثنى من Git — لا ترفعه.
- بعد أي تسريب محتمل، بدّل المفتاح من لوحة Chargily.
- تفعيل الخطة يتم **فقط** عند webhook موقّع ومطابق للمبلغ، وليس بمجرد رجوع المستخدم لصفحة النجاح.

## الخلاصة

المنصة لا تطلب منك "Public key" لتضعه في المشروع — تجاهله. المطلوب فقط:

1. اجعل `CHARGILY_MODE=live`.
2. سجّل رابط الـ webhook أعلاه في Developers Corner.
3. أعد إنشاء الخدمات.

تعديلك الحالي لم يُطبَّق بعد، و `CHARGILY_MODE=production` سيُسقِط الخدمة عند أول إعادة تشغيل إن لم تُصحّحه.
