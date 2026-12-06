# مساحة عمل التأكيد الكاملة + تبسيط لوحة التحكم — خطة التنفيذ

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** تحويل التأكيد في Ordium من «تسجيل نتيجة» إلى مساحة عمل يومية كاملة لفريق التأكيد (طابور، شاشة اتصال، تعديل الطلبية، إعادة الاتصال، حدّ المحاولات، أسباب الإلغاء، أداء كل مؤكِّد، زيادة قيمة الطلب)، مع تقليص القائمة الجانبية من 11 عنصرًا في 6 مجموعات إلى 8 عناصر في 4 مجموعات دون حذف أي ميزة.

**Architecture:** كل قواعد التأكيد تبقى في `apply_confirmation` (`api/app/services/confirmation_service.py`) — المصدر الوحيد لانتقالات الحالة، يستعمله الإدخال اليدوي وواتساب. حالة الطابور تُخزَّن كأعمدة على `orders` (لا جدول جديد) لأن لكل طلبية حالة طابور واحدة. هوية المؤكِّد تأتي من الـ control-plane في ترويسات موثوقة لا يقبلها الـ API إلا مع المفتاح الداخلي. الواجهة: صفحة «التأكيد» تصبح الطابور، وإعدادات واتساب تنتقل إلى الإعدادات.

**Tech Stack:** FastAPI + SQLAlchemy + Alembic (`api/migrations/versions`)، control-plane FastAPI، React + Vite + Tailwind، i18n في `web/src/i18n/{ar,fr,en}.json`.

**Spec:** هذه الوثيقة نفسها (القرارات في قسم «القرارات المثبّتة»)، مع `PRODUCT.md` ومواصفة الفريق `docs/superpowers/specs/2026-11-20-team-invitations-design.md`.

## القرارات المثبّتة

| # | القرار | القيمة |
|---|---|---|
| D1 | نتائج المكالمة | `confirmed`, `cancelled`, `no_answer`, `callback`, `wrong_number`, `duplicate`, `postponed`, `needs_review` |
| D2 | أسباب الإلغاء (إجبارية مع `cancelled`) | `changed_mind`, `price_too_high`, `delivery_fee`, `delivery_too_slow`, `ordered_elsewhere`, `never_ordered`, `out_of_coverage`, `other` |
| D3 | `wrong_number` و`duplicate` | تُلغي الطلبية (`OrderStatus.CANCELLED`) مع السبب نفسه كـ `reason_code`؛ `wrong_number` يُحتسب «سيئًا» في المعايرة، `duplicate` لا |
| D4 | `callback` | يتطلب `callback_at` في المستقبل خلال 14 يومًا؛ لا يزيد عدّاد المحاولات |
| D5 | `postponed` | الزبون يريد الاستلام لاحقًا: يتطلب `callback_at` خلال 60 يومًا؛ الطلبية تبقى `pending` وتخرج من الطابور حتى الموعد |
| D6 | حدّ المحاولات | إعداد للتاجر `max_attempts` افتراضي **4** (مسموح 1–10)؛ يُحتسب فقط `no_answer` |
| D7 | الفاصل بين محاولات «لا يرد» | `retry_interval_minutes` افتراضي **120** (مسموح 15–1440) |
| D8 | ساعات الاتصال | `call_hours_start` = `08:00`، `call_hours_end` = `21:00`، بتوقيت `Africa/Algiers`؛ أي موعد خارجها يُنقل إلى بداية الفترة التالية |
| D9 | بعد استنفاد المحاولات | `on_max_attempts` = `unreachable` (افتراضي: تخرج من الطابور إلى قائمة «تعذّر الوصول» ويقرر التاجر) أو `cancel` (إلغاء تلقائي بسبب `unreachable`). مبدأ المنتج 4: لا إلغاء صامت افتراضيًا |
| D10 | ترتيب الطابور | (1) مواعيد إعادة اتصال حان وقتها، الأقدم موعدًا أولًا؛ (2) لم تُتصل بعد، الأقدم إنشاءً أولًا؛ (3) «لا يرد» حان وقت إعادتها، الأقل محاولات ثم الأقدم آخر محاولة |
| D11 | من يدخل الطابور | `status = pending` و`environment` الحالي، وليست مرفوضة بقرار REJECT (المرفوضة تبقى في «بانتظار القرار»)، و`queue_state = 'open'` |
| D12 | حجز الطلبية | من يفتح الطلبية في الطابور يحجزها **10 دقائق** (`claim_ttl`)، يتجدد مع كل حفظ؛ لا يستطيع غيره فتحها في وضع الاتصال (يراها للقراءة فقط) |
| D13 | التوزيع | الإصدار الأول: طابور مشترك («التالي») + إسناد يدوي اختياري لعضو. التوزيع الدوري التلقائي مؤجّل (YAGNI) |
| D14 | تعديل الطلبية | مسموح ما دامت `pending` أو `confirmed` ولم تُنشأ لها شحنة مرسلة. الحقول: الاسم، الهاتف، الولاية، البلدية، العنوان، نوع التوصيل ونقطة المكتب، أسطر المنتجات (كمية/حذف/إضافة من الكتالوج)، المبلغ الإجمالي، ملاحظة |
| D15 | الهاتف والعنوان عند التعديل | لا يُعدَّل صف `phone_identifiers`/`address_identifiers` المشترك أبدًا؛ تُربط الطلبية بمعرّف جديد عبر `IdentityService` (get-or-create). لا إعادة تقييم للخطر تلقائيًا؛ تظهر شارة «عُدِّلت بعد التقييم» |
| D16 | المتجر المصدر | التعديلات لا تُرسل إلى Shopify/YouCan/WooCommerce في هذه الخطة؛ تظهر ملاحظة في النموذج. يُرسل webhook `order.updated` لأصحاب المتاجر المخصّصة |
| D17 | زيادة قيمة الطلب | `upsell_amount` = الفرق الموجب في `total_amount` الناتج عن تعديلات أُجريت أثناء الحجز، يُنسب لصاحب الحجز |
| D18 | هوية المؤكِّد | ترويستان `X-Ordium-Actor-Id` (معرّف عضو الفريق، أو `owner`) و`X-Ordium-Actor-Name`، يضيفهما الـ control-plane مع `X-ORDIUM-Internal-Key`؛ من دونه يكون الفاعل `api_key:<id>` |
| D19 | أداء المؤكِّد | لكل فاعل: المكالمات، المؤكَّد، الملغى، نسبة التأكيد، **نسبة التسليم من المؤكَّد** (من `OrderOutcome`)، مجموع الزيادة، متوسط زمن المعالجة |
| D20 | رسالة «لم نتمكن من الوصول إليك» عبر واتساب | تُرسل مرة واحدة بعد أول `no_answer` إذا كان واتساب مفعّلًا والقالب `ordium_unreachable` معتمدًا؛ معطّلة حتى موافقة Meta |

## القائمة الجانبية الجديدة (التبسيط)

| قبل (11 عنصرًا / 6 مجموعات) | بعد (8 / 4) | مصير العنصر |
|---|---|---|
| الرئيسية: نظرة عامة، التحليلات | **الرئيسية:** نظرة عامة | التحليلات تنتقل إلى «التقارير» |
| الطلبات: الطلبات، التأكيد، بانتظار القرار | **العمل اليومي:** التأكيد، الطلبات، الشحن | «بانتظار القرار» + «الشحنات» = صفحة «الشحن» بتبويبين |
| الشحن: الشحنات، المخزون | ← المخزون ضمن العمل اليومي | «المخزون» يبقى عنصرًا مستقلًا |
| المتجر: ربط المتجر | ← الإعدادات › المتجر › ربط المتجر | ميزة إعداد لمرة واحدة؛ يبقى الرابط في بطاقة الانطلاق |
| المخاطر: تحليل المخاطر، قواعد المخاطر، طلب تجريبي | **المخاطر:** تحليل المخاطر، القواعد | «طلب تجريبي» تبويب داخل «القواعد» (يظهر في TEST فقط كما هو) |
| — | **التقارير:** التحليلات | تضم إحصاءات التأكيد وأداء المؤكِّدين |

العمل اليومي النهائي: التأكيد، الطلبات، الشحن، المخزون. شريط الجوال: نظرة عامة، التأكيد، الطلبات، الشحن، المزيد.

لا يُحذف أي عنصر. الشيء الوحيد الذي يُزال هو **تكرار**: مكوّن `OrderConfirmationMetrics` يُعرض الآن في صفحة التأكيد، وسيُعرض في التحليلات فقط (مع ملخص صغير من سطر واحد فوق الطابور).

الروابط القديمة تبقى صالحة: `#/pending` ← `#/shipping/pending`، `#/shipments` ← `#/shipping`، `#/simulator` ← `#/rules/test`، `#/integrations` ← `#/settings/integrations`، `#/analytics` يبقى كما هو.

الصفحة الأولى حسب الدور: من يملك `orders.confirm` دون `analytics.view` (دور «تأكيد») يفتح على الطابور مباشرة، والبقية على «نظرة عامة».

## Global Constraints

- كل نص في الواجهة موجود في `ar.json` و`fr.json` و`en.json`؛ العربية افتراضية RTL.
- الألوان من شعار Ordium فقط: سماوي على كحلي، ممنوع البنفسجي، ممنوع ألوان جديدة. الحالات تستعمل الرموز الموجودة في `dashboard-2027.css`.
- أهداف اللمس ≥ 44px؛ كل شيء قابل للتشغيل بلوحة المفاتيح مع تركيز ظاهر.
- كل مسار جديد في لوحة التحكم يحتاج قاعدة في `control-plane/app/core/permissions.py::_RULES` (اختبار `test_team` يتحقق من التغطية). القراءة: `orders.view`؛ الكتابة في التأكيد: `orders.confirm`؛ إعدادات التأكيد: `settings.manage`؛ أداء المؤكِّدين: `analytics.view`.
- عزل كل الاستعلامات بـ `merchant_id` + `environment` + `store_id` المختار كما في `orders.py`.
- الاختبارات تعمل في حاوية مؤقتة (الخادم هو الإنتاج): 
  `docker run --rm -v "$PWD/api:/src:ro" --entrypoint sh ordium-api:ec2 -c 'cp -r /src /tmp/w && cd /tmp/w && pip install -q --target /tmp/t pytest && PYTHONPATH=/tmp/t:/tmp/w python -m pytest -q <path>'` (ونفسه للـ control-plane بـ `ordium-control-plane:ec2`).
- فحص الواجهة: `cd web && npm run lint && npm run validate:web`.
- الـ commit يحتاج موافقة صاحب المشروع؛ النشر يتم بعد كل مرحلة مكتملة (مع وسم صور الرجوع `:pre-confirm-<phase>`).
- ممنوع اختلاق أرقام أو شهادات في الواجهة.

## Review Focus

1. **مؤكِّدان يضغطان «التالي» في اللحظة نفسها** ← يحصل كلٌّ على طلبية مختلفة. اختبار `test_next_claims_distinct_orders_concurrently` في المهمة 3 (PostgreSQL `FOR UPDATE SKIP LOCKED`؛ على SQLite تحديث شرطي `UPDATE ... WHERE claimed_by IS NULL OR claimed_until < now`).
2. **موعد إعادة اتصال 23:30 بتوقيت الجزائر أو يوم جمعة مساءً** ← يُنقل إلى 08:00 من اليوم التالي، والتخزين بـ UTC. اختبار `test_callback_outside_call_hours_moves_to_next_window` في المهمة 2.
3. **تعديل طلبية بعد أن أنشأ المرسِل الآلي شحنتها** ← 409 برسالة واضحة، لا تعديل جزئي. اختبار `test_edit_rejected_once_shipment_sent` في المهمة 4.
4. **رد واتساب «تأكيد» يصل بينما مؤكِّد يحجز الطلبية** ← رد الزبون يُطبَّق، الحجز يُحرَّر، وشاشة المؤكِّد تعرض «أكّدها الزبون عبر واتساب» عند الحفظ التالي (409 بنوع `already_resolved`). اختبار `test_whatsapp_reply_releases_claim` في المهمة 3.
5. **تغيير الهاتف إلى رقم موجود في القائمة السوداء أو رقم غير جزائري** ← يُرفض الرقم غير الصالح (422)، والرقم المحظور يُقبل مع إظهار شارة الحظر وإجبار `needs_review`. اختبار `test_edit_phone_to_blocked_number_flags_review` في المهمة 4.

---

## المرحلة 1 — الأساس في الخادم

### Task 1: نموذج البيانات والهجرة

**Files:**
- Create: `api/migrations/versions/c8e1a4f2b9d3_confirmation_workspace.py`
- Modify: `api/app/models/order.py`، `api/app/models/order_confirmation_attempt.py`، `api/app/models/merchant.py`، `api/app/models/enums.py`
- Test: `api/tests/test_confirmation_workspace_models.py`

**Interfaces:**
- Produces:
  - `Order`: `queue_state: str` (`open` | `scheduled` | `unreachable` | `closed`, افتراضي `open`)، `callback_at: datetime | None`، `attempt_count: int = 0`، `last_attempt_at: datetime | None`، `assigned_to: str | None` (String 64)، `claimed_by: str | None`، `claimed_until: datetime | None`، `edited_after_scoring: bool = False`، `pending_upsell: Decimal | None` (Numeric 12,2). فهرس `ix_orders_queue` على (`merchant_id`, `environment`, `queue_state`, `callback_at`).
  - `OrderConfirmationAttempt`: `actor_id: str | None`، `actor_name: str | None` (String 120)، `reason_code: str | None` (String 40)، `callback_at: datetime | None`، `upsell_amount: Decimal | None` (Numeric 12,2)، `handle_seconds: int | None`.
  - `Merchant`: `confirmation_max_attempts: int = 4`، `confirmation_retry_minutes: int = 120`، `confirmation_call_start: str = "08:00"`، `confirmation_call_end: str = "21:00"`، `confirmation_on_max: str = "unreachable"`.
  - `enums.ConfirmationOutcome` (D1) و`enums.CancelReason` (D2) و`enums.QueueState`.
- الهجرة تملأ القيم الحالية: `attempt_count` = عدد محاولات `no_answer` لكل طلبية، `last_attempt_at` = آخرها، `queue_state = 'closed'` لكل طلبية ليست `pending`.

- [ ] **Step 1:** اختبار `test_new_order_defaults_to_open_queue` (طلبية جديدة: `queue_state == "open"`, `attempt_count == 0`) و`test_merchant_confirmation_defaults` (القيم 4، 120، `"08:00"`، `"21:00"`، `"unreachable"`).
- [ ] **Step 2:** تشغيله ← FAIL (`AttributeError`).
- [ ] **Step 3:** الأعمدة والـ enums والهجرة، مع `downgrade` كامل.
- [ ] **Step 4:** تشغيل الاختبار + `test_models.py` + `test_db.py` ← PASS. تشغيل `alembic upgrade head` ثم `downgrade -1` على نسخة SQLite مؤقتة ← بلا أخطاء.
- [ ] **Step 5:** commit (بعد الموافقة) `feat(confirmation): queue state and agent fields`.

### Task 2: قواعد النتائج والجدولة في `apply_confirmation`

**Files:**
- Create: `api/app/services/confirmation_schedule.py`
- Modify: `api/app/services/confirmation_service.py`، `api/app/schemas/order_confirmation.py`، `api/app/services/outcome_service.py`
- Test: `api/tests/test_confirmation_rules.py`

**Interfaces:**
- Consumes: أعمدة Task 1.
- Produces:
  - `next_call_window(at: datetime, start: str, end: str, tz: str = "Africa/Algiers") -> datetime` — يعيد `at` إن كان داخل الساعات، وإلا بداية الفترة التالية (UTC).
  - `apply_confirmation(db, order, *, channel, outcome, notes=None, api_key_id=None, update_status=True, notify=False, actor: Actor | None = None, reason_code: str | None = None, callback_at: datetime | None = None, handle_seconds: int | None = None, now: datetime | None = None) -> OrderConfirmationAttempt`
  - `@dataclass Actor(id: str, name: str | None)` في `confirmation_service.py`.
  - `ConfirmationAttemptCreate` تقبل `reason_code`, `callback_at`, `handle_seconds` مع تحقق: `cancelled`/`wrong_number`/`duplicate` يتطلب سببًا (للأخيرين يُضبط تلقائيًا)، `callback`/`postponed` يتطلبان `callback_at` ضمن D4/D5.
- السلوك بعد كل نتيجة:
  - `confirmed`/`cancelled`/`wrong_number`/`duplicate` ← `queue_state = 'closed'`، تحرير الحجز.
  - `no_answer` ← `attempt_count += 1`؛ إن بلغ `max_attempts` ← D9؛ وإلا `queue_state = 'scheduled'`، `callback_at = next_call_window(now + retry)`.
  - `callback`/`postponed` ← `queue_state = 'scheduled'`، `callback_at = next_call_window(callback_at)`.
  - `needs_review` ← يبقى `open`، يُحرَّر الحجز.
  - `outcome_service`: `wrong_number` و`unreachable` سببان «سيئان»؛ `duplicate` ليس سيئًا.

- [ ] **Step 1:** الاختبارات:
  - `test_no_answer_schedules_retry_after_interval` (now=10:00 الجزائر ← `callback_at` = 12:00)
  - `test_callback_outside_call_hours_moves_to_next_window` (22:30 ← 08:00 الغد)
  - `test_fourth_no_answer_marks_unreachable` (`queue_state == "unreachable"`, status يبقى `pending`)
  - `test_fourth_no_answer_cancels_when_merchant_chose_cancel` (status `cancelled`, `reason_code == "unreachable"`)
  - `test_cancel_without_reason_is_rejected` (422 عبر المسار)
  - `test_wrong_number_cancels_and_counts_bad`
  - `test_callback_does_not_increment_attempts`
  - `test_postponed_beyond_60_days_rejected`
  - `test_existing_four_outcomes_still_work` (توافق رجعي لـ API الحالي ولواتساب)
- [ ] **Step 2:** تشغيلها ← FAIL.
- [ ] **Step 3:** التنفيذ. `zoneinfo.ZoneInfo("Africa/Algiers")`؛ `now` قابل للحقن للاختبار.
- [ ] **Step 4:** الاختبارات + `test_notification_events.py` + `test_journey_fixes.py` ← PASS.
- [ ] **Step 5:** commit `feat(confirmation): outcomes, cancel reasons, retry schedule`.

### Task 3: هوية المؤكِّد، الطابور، والحجز

**Files:**
- Create: `api/app/api/v1/confirmation_queue.py`، `api/app/services/confirmation_queue_service.py`، `api/app/api/actor.py`
- Modify: `api/app/api/v1/router.py`، `api/app/api/v1/orders.py` (تمرير `actor`)، `api/app/services/whatsapp_service.py` (تحرير الحجز)، `control-plane/app/api/dashboard_proxy.py`، `control-plane/app/core/permissions.py`
- Test: `api/tests/test_confirmation_queue.py`، `control-plane/tests/test_actor_headers.py`

**Interfaces:**
- Consumes: `Actor`, `apply_confirmation` (Task 2).
- Produces:
  - `get_actor(request: Request, api_key: ApiKey) -> Actor` — يقرأ D18 فقط إن طابق `X-ORDIUM-Internal-Key` السرَّ الداخلي، وإلا `Actor(id=f"api_key:{api_key.id}", name=None)`.
  - `GET /api/v1/confirmation/queue?scope=all|mine|unreachable|scheduled&limit=50` ← `{"data": [QueueItem], "counts": {"due": int, "scheduled": int, "unreachable": int, "mine": int}}`. `QueueItem`: `order_id, external_order_id, customer_name, phone, wilaya, total_amount, decision, risk_score, attempt_count, callback_at, assigned_to, claimed_by, last_outcome, created_at`.
  - `POST /api/v1/confirmation/queue/next` ← يحجز ويعيد `{"order_id": str, "claimed_until": datetime}` أو 204 إن فرغ الطابور. يفضّل المُسند لهذا الفاعل ثم غير المُسند (D10, D13).
  - `POST /api/v1/orders/{id}/claim` (حجز طلبية محددة، 409 `claimed_by_other` مع اسم الحاجز) و`DELETE /api/v1/orders/{id}/claim`.
  - `PUT /api/v1/orders/{id}/assignee` جسمه `{"assigned_to": str | null}` (يتطلب `orders.confirm`).
  - حفظ محاولة من شخص غير الحاجز أثناء صلاحية الحجز ← 409 `claimed_by_other`؛ على طلبية أُغلقت ← 409 `already_resolved`.
  - control-plane: يضيف الترويسات من جلسة العضو (`member.id` أو `owner`، والاسم المعروض) + المفتاح الداخلي؛ ويحذف أي ترويسات `X-Ordium-Actor-*` قادمة من المتصفح.
  - قواعد صلاحيات: `^/confirmation/queue$` قراءة `orders.view`؛ `^/confirmation/queue/next$` و`^/orders/{uuid}/(claim|assignee)$` كتابة `orders.confirm`.

- [ ] **Step 1:** الاختبارات:
  - `test_queue_order_follows_rules` (D10 بثلاث فئات مختلطة)
  - `test_rejected_and_closed_orders_not_in_queue`
  - `test_next_claims_distinct_orders_concurrently` (خيطان، جلستان)
  - `test_expired_claim_can_be_taken`
  - `test_save_by_non_claimer_conflicts`
  - `test_whatsapp_reply_releases_claim`
  - `test_actor_header_ignored_without_internal_key`
  - `test_queue_isolated_by_store_and_environment`
  - control-plane: `test_proxy_sets_actor_and_strips_browser_actor_headers`، و`test_team` يمر مع القواعد الجديدة.
- [ ] **Step 2:** تشغيلها ← FAIL.
- [ ] **Step 3:** التنفيذ. الحجز ذرّي: PostgreSQL `with_for_update(skip_locked=True)`، SQLite تحديث شرطي ثم التحقق من `rowcount`.
- [ ] **Step 4:** الاختبارات + `test_api_boundaries.py` + `test_deep_environment_isolation.py` + اختبارات control-plane كاملة ← PASS.
- [ ] **Step 5:** commit `feat(confirmation): agent identity, queue and claims`.

### Task 4: تعديل الطلبية

**Files:**
- Create: `api/app/services/order_edit_service.py`، `api/app/schemas/order_edit.py`
- Modify: `api/app/api/v1/orders.py` (مسار PATCH)، `api/app/services/webhook_service.py` (حدث `order.updated`)، `control-plane/app/core/permissions.py` (السطر 74 يغطي المسار أصلًا بـ `orders.confirm` — يُتحقق فقط)
- Test: `api/tests/test_order_edit.py`

**Interfaces:**
- Consumes: `Actor`, `get_actor` (Task 3)، `IdentityService` الموجود لإنشاء معرّفات الهاتف/العنوان.
- Produces:
  - `OrderEdit` (Pydantic، كل الحقول اختيارية): `first_name, last_name, phone, wilaya, commune, address, delivery_type, stop_desk_id, total_amount, note, items: list[OrderItemEdit] | None` حيث `OrderItemEdit(id: UUID | None, product_id: UUID | None, quantity: int >= 1, unit_price: Decimal | None, remove: bool = False)`.
  - `PATCH /api/v1/orders/{id}` ← يعيد `OrderListResponse` المحدّث. شروط D14؛ 409 `not_editable` مع السبب.
  - `OrderEditService.apply(order, edit, actor) -> OrderEditResult(changes: dict[str, tuple], total_delta: Decimal)`. يكتب `AuditLog` بالفروق، يضبط `edited_after_scoring = True` عند تغيّر الهاتف/العنوان/المنتجات، ويحدّث حجز المخزون عبر `InventoryService` عند تغيّر الكميات.
  - إن كان المعدِّل هو الحاجز و`total_delta > 0` ← يُخزَّن مؤقتًا على الحجز ويُكتب في `upsell_amount` للمحاولة التالية لهذا الفاعل (D17). (عمود `pending_upsell` من Task 1).
  - إن لم يُعطَ `total_amount` وتغيّرت المنتجات ← يُعاد حسابه = Σ(quantity × unit_price) + رسوم التوصيل الحالية.

- [ ] **Step 1:** الاختبارات:
  - `test_edit_address_links_new_identifier_without_touching_shared_row`
  - `test_edit_rejected_once_shipment_sent`
  - `test_edit_phone_invalid_rejected` (422)
  - `test_edit_phone_to_blocked_number_flags_review`
  - `test_quantity_change_adjusts_reserved_stock`
  - `test_upsell_recorded_on_next_attempt_by_claimer`
  - `test_edit_writes_audit_diff_and_webhook`
  - `test_edit_by_viewer_forbidden` (control-plane)
- [ ] **Step 2–4:** FAIL ← تنفيذ ← PASS مع `test_inventory*.py` و`test_shipping*`.
- [ ] **Step 5:** commit `feat(orders): edit order during confirmation`.

### Task 5: إعدادات التأكيد وأداء المؤكِّدين

**Files:**
- Modify: `api/app/api/v1/confirmation_settings.py`، `api/app/api/v1/order_confirmation_metrics.py`، `api/app/repositories/order_repository.py`، `control-plane/app/core/permissions.py`
- Test: `api/tests/test_confirmation_settings_rules.py`، `api/tests/test_agent_performance.py`

**Interfaces:**
- Produces:
  - `ConfirmationSettings` تضيف: `max_attempts`، `retry_interval_minutes`، `call_hours_start`، `call_hours_end`، `on_max_attempts` بالحدود في D6–D9 (`end > start`، صيغة `HH:MM`).
  - `GET /api/v1/order-confirmation-metrics/agents?preset=last_30_days` ← `{"data": [{"actor_id", "actor_name", "calls", "confirmed", "cancelled", "confirm_rate", "delivered_of_confirmed_rate", "upsell_total", "avg_handle_seconds"}]}` (D19). الفاعلون `api_key:*` يُجمعون تحت «النظام/API»، وواتساب الآلي تحت «واتساب».
  - `GET /api/v1/order-confirmation-metrics/cancel-reasons` ← عدد لكل سبب D2.
  - صلاحية `analytics.view` للمسارين.
- [ ] **Step 1:** `test_settings_bounds_enforced`، `test_agent_rates_use_only_that_agents_orders`، `test_delivered_rate_counts_outcomes`، `test_cancel_reason_breakdown`.
- [ ] **Step 2–4:** FAIL ← تنفيذ ← PASS.
- [ ] **Step 5:** commit، ثم **نشر المرحلة 1** (هجرة API، إعادة بناء `api` و`control-plane`، وسم `:pre-confirm-1`). الواجهة الحالية تبقى تعمل لأن الـ API متوافق رجعيًا.

---

## المرحلة 2 — مساحة عمل المؤكِّد في الواجهة

### Task 6: الطابور

**Files:**
- Create: `web/src/components/dashboard/confirmation/ConfirmationQueue.tsx`، `.../confirmation/QueueTabs.tsx`، `.../confirmation/useConfirmationQueue.ts`
- Modify: `web/src/components/dashboard/ConfirmationView.tsx`، `web/src/lib/api/client.ts`، `web/src/i18n/{ar,fr,en}.json`

**Interfaces:**
- Consumes: مسارات Task 3.
- Produces: `ConfirmationView` يعرض: سطر ملخص (حان وقتها، مجدولة، تعذّر الوصول، المُسنَدة لي)، تبويبات `QueueTabs` بنفس الأربع، قائمة بطاقات مضغوطة (الاسم، الهاتف، الولاية، المبلغ، شارة الخطر، المحاولات `2/4`، موعد إعادة الاتصال)، وزر رئيسي واحد كبير **«ابدأ الاتصال»** يستدعي `/queue/next` ويفتح شاشة الاتصال. تحديث كل 30 ثانية وعند العودة للتبويب.
- حالة فارغة: «لا طلبيات للاتصال الآن» + وقت أقرب موعد قادم.

- [ ] **Step 1:** إضافة دوال العميل `getConfirmationQueue`, `claimNext`, `claimOrder`, `releaseOrder`, `assignOrder`.
- [ ] **Step 2:** المكوّنات + المفاتيح في اللغات الثلاث.
- [ ] **Step 3:** `npm run lint && npm run validate:web` ← بلا أخطاء.
- [ ] **Step 4:** سيناريو Playwright في بيئة `~/qa-journey` (نسخة SQLite المعزولة): 5 طلبيات بحالات مختلفة ← الترتيب يطابق D10 بالعربية والفرنسية، على عرض 390px و1280px.
- [ ] **Step 5:** commit `feat(web): confirmation queue`.

### Task 7: شاشة الاتصال

**Files:**
- Create: `.../confirmation/CallScreen.tsx`، `.../confirmation/OutcomeBar.tsx`، `.../confirmation/CallbackPicker.tsx`، `.../confirmation/CancelReasonSheet.tsx`
- Modify: `web/src/i18n/*.json`

**Interfaces:**
- Consumes: `GET /orders/{id}`، `GET/POST /orders/{id}/confirmation-attempts`، الحجز (Task 3).
- Produces: شاشة واحدة (لوحة كاملة على الجوال، عمودان على الحاسوب):
  - الأعلى: الاسم، **زر اتصال** (`tel:`) و**زر واتساب** (`https://wa.me/213…`) بحجم 48px، عدّاد الحجز.
  - الوسط: المنتجات والمبلغ والعنوان (قابلة للتعديل — Task 8)، سبب درجة الخطر في سطر واحد، آخر 3 محاولات بملاحظاتها، تاريخ الزبون (طلبات سابقة/مُسلَّمة/مرتجعة).
  - الأسفل ثابت: `OutcomeBar` بثلاثة أزرار كبيرة — **مؤكَّد**، **لا يرد**، **ملغى** — وزر «المزيد» يفتح: إعادة الاتصال لاحقًا، رقم خاطئ، مكرَّرة، مؤجَّلة، تحتاج مراجعة. حقل ملاحظة اختياري.
  - «ملغى» يفتح `CancelReasonSheet` (D2) — نقرة واحدة على السبب تحفظ.
  - `CallbackPicker`: اختيارات سريعة (بعد ساعة، بعد 3 ساعات، غدًا صباحًا، تاريخ محدد) تحترم ساعات الاتصال.
  - بعد الحفظ: الانتقال تلقائيًا للطلبية التالية (`/queue/next`)، مع رسالة تراجع 5 ثوانٍ لا تُرسل الطلب قبل انتهائها.
  - اختصارات لوحة المفاتيح: `1` مؤكَّد، `2` لا يرد، `3` ملغى، `C` اتصال، `N` التالي، `Esc` رجوع (يحرّر الحجز).
  - 409 `claimed_by_other`/`already_resolved` ← رسالة واضحة وانتقال للتالي.
  - `handle_seconds` = الزمن من فتح الشاشة حتى الحفظ.
- [ ] **Step 1–2:** المكوّنات + الترجمة.
- [ ] **Step 3:** lint + validate.
- [ ] **Step 4:** Playwright: دورة كاملة (التالي ← لا يرد ← التالي ← ملغى بسبب ← التالي ← مؤكَّد) + اختصارات المفاتيح + محاكاة 409. لقطة 390px بالعربية.
- [ ] **Step 5:** commit `feat(web): call screen`.

### Task 8: تعديل الطلبية في الشاشة وفي درج الطلبية

**Files:**
- Create: `.../confirmation/OrderEditForm.tsx`
- Modify: `CallScreen.tsx`، `web/src/components/dashboard/OrderDetailDrawer.tsx` (زر «تعديل» يفتح النموذج نفسه)، `web/src/i18n/*.json`

**Interfaces:**
- Consumes: `PATCH /orders/{id}` (Task 4)، قائمة الولايات/البلديات من `/geo`، الكتالوج من `/inventory`.
- Produces: نموذج على مستوى الحقل (نقر على العنوان أو الكمية لتعديله مباشرة)، يعرض فرق المبلغ مباشرة («+1 200 دج»)، ملاحظة D16 للمتاجر المربوطة، وشارة «عُدِّلت بعد التقييم».
- [ ] **Step 1–4:** تنفيذ ← lint ← Playwright (تغيير بلدية + زيادة كمية ← المبلغ يتحدّث، المحاولة التالية تحمل الزيادة، الدرج يعرض الشارة).
- [ ] **Step 5:** commit، ثم **نشر المرحلة 2** (`web` فقط، وسم `:pre-confirm-2`).

---

## المرحلة 3 — تبسيط لوحة التحكم

### Task 9: القائمة الجانبية الجديدة والروابط القديمة

**Files:**
- Modify: `web/src/components/dashboard/DashboardSidebar.tsx`، `web/src/components/dashboard/DashboardLayout.tsx` (`parseRoute`/`routeToHash`، العناوين، الصفحة الأولى حسب الدور)، `web/src/lib/permissions.tsx`، `web/src/i18n/*.json`

**Interfaces:**
- Produces:
  - `DashboardTab` يصبح: `overview | confirmation | orders | shipping | inventory | network | rules | analytics | settings` (أُزيلت `pending`, `shipments`, `simulator`, `integrations` كتبويبات عليا فقط).
  - `LEGACY_ROUTES: Record<string, string>` = خريطة إعادة التوجيه في قسم «القائمة الجانبية الجديدة»، تُطبَّق في `parseRoute` باستبدال الـ hash (`history.replaceState`).
  - `defaultTabFor(access) -> DashboardTab`: `confirmation` إذا `access.has('orders.confirm') && !access.has('analytics.view')`، وإلا `overview`.
  - شريط الجوال: `overview, confirmation, orders, shipping` + «المزيد».
  - شارة رقمية على «التأكيد» = `counts.due`، وعلى «الشحن» = عدد بانتظار القرار.
- [ ] **Step 1:** التنفيذ.
- [ ] **Step 2:** lint + validate.
- [ ] **Step 3:** Playwright: كل رابط قديم يصل إلى الصفحة الصحيحة؛ عضو بدور «تأكيد» يفتح على الطابور ولا يرى إلا ما يسمح به؛ المالك يرى 8 عناصر في 4 مجموعات.
- [ ] **Step 4:** commit `refactor(web): simpler navigation`.

### Task 10: صفحة «الشحن» الموحّدة، و«طلب تجريبي» داخل القواعد، و«ربط المتجر» في الإعدادات

**Files:**
- Create: `web/src/components/dashboard/ShippingView.tsx` (غلاف تبويبين يعيد استعمال `PendingView` و`ShipmentsView` كما هما)
- Modify: `RulesEngineView.tsx` (تبويب «جرّب» يعرض `SimulatorView` في TEST فقط)، `settings/SettingsView.tsx` (عنصر `integrations` في مجموعة «المتجر» يعرض `IntegrationsView`)، `MerchantOnboarding.tsx` و`OverviewView.tsx` (الروابط الجديدة)، `OrdersView.tsx` (`onOpenSimulator` ← `rules/test`)، `web/src/i18n/*.json`

**Interfaces:**
- Produces: `ShippingView({ initialTab: 'pending' | 'shipments' })` — التبويب الافتراضي «بانتظار القرار» إذا كان فيه عناصر، وإلا «الشحنات». `PlanLockNotice` يُعرض مرة واحدة فوق التبويبين.
- [ ] **Step 1–3:** التنفيذ ← lint ← Playwright (كل الوظائف السابقة لكل صفحة تعمل في مكانها الجديد: قبول وإرسال من «بانتظار القرار»، فلترة الشحنات، إرسال طلب تجريبي، ربط متجر).
- [ ] **Step 4:** commit.

### Task 11: نقل إعدادات التأكيد والإحصاءات

**Files:**
- Create: `web/src/components/dashboard/settings/ConfirmationRulesPanel.tsx`، `web/src/components/dashboard/analytics/AgentPerformance.tsx`، `.../analytics/CancelReasons.tsx`
- Modify: `settings/SettingsView.tsx` (مجموعة جديدة «التأكيد»: «واتساب التلقائي» = `ConfirmationSettingsPanel` الحالي، «قواعد الاتصال» = `ConfirmationRulesPanel`)، `ConfirmationView.tsx` (إزالة الإعدادات والمقاييس الكاملة منه)، `AnalyticsView.tsx` (قسم «التأكيد»: `OrderConfirmationMetrics` + `AgentPerformance` + `CancelReasons`)، `web/src/i18n/*.json`

**Interfaces:**
- Consumes: Task 5.
- Produces: `ConfirmationRulesPanel` بحقول D6–D9 مع شرح سطر واحد لكل حقل ومعاينة («بعد 4 محاولات دون رد، تنتقل الطلبية إلى قائمة تعذّر الوصول»). `AgentPerformance`: جدول مرتّب حسب نسبة التسليم من المؤكَّد، يتحول إلى بطاقات على الجوال.
- [ ] **Step 1–3:** التنفيذ ← lint ← Playwright (تغيير `max_attempts` إلى 2 ← المحاولة الثانية «لا يرد» تنقل الطلبية إلى «تعذّر الوصول»).
- [ ] **Step 4:** commit، ثم **نشر المرحلة 3** (`web`، وسم `:pre-confirm-3`) ومراجعة بصرية كاملة بالعربية والفرنسية والإنجليزية على 390px و1280px.

---

## المرحلة 4 — المتابعة الآلية (معلّقة على Meta)

### Task 12: رسالة «لم نتمكن من الوصول إليك»

**Files:**
- Modify: `api/app/services/whatsapp_service.py`، `api/app/services/confirmation_service.py`، `api/app/core/config.py` (`WHATSAPP_UNREACHABLE_TEMPLATE`، فارغ افتراضيًا = معطّل)
- Test: `api/tests/test_whatsapp_unreachable.py`

**Interfaces:**
- Produces: بعد أول `no_answer` يدوي، إن كان واتساب مفعّلًا للتاجر والقالب مضبوطًا ← رسالة واحدة بزرّي «أكّد» و«ألغِ» تمر بنفس معالجة الردود الحالية. لا تكرار لنفس الطلبية.
- [ ] **Step 1:** `test_sent_once_after_first_no_answer`، `test_not_sent_when_template_unset`، `test_reply_confirms_and_closes_queue`.
- [ ] **Step 2–4:** FAIL ← تنفيذ ← PASS.
- [ ] **Step 5:** commit؛ النشر مع بقاء القالب فارغًا. **خارج الكود:** تقديم القالب `ordium_unreachable` لـ Meta مع القالب الحالي.

---

## المرحلة 5 — وضع «الوكالة» (قرار مطلوب من صاحب المشروع، بلا مهام بعد)

إن كان Ordium سيؤكّد بموظفيه لحساب التجّار، يلزم بعد المراحل 1–4:
- حساب «وكالة» في الـ control-plane يرى طوابير عدة تجّار بموافقة كل تاجر، ويُفرض العزل بالتاجر في كل استعلام.
- `actor_id` الحالي يصلح كما هو لموظفي الوكالة (لا تغيير في الـ API).
- تسعير لكل طلبية مؤكَّدة أو مُسلَّمة في Chargily، بجانب الاشتراكات الحالية.
- تقرير أسبوعي لكل تاجر من مسارات Task 5.

تُكتب لهذه المرحلة مواصفة وخطة مستقلتان بعد القرار.

---

## ما يبقى خارج هذه الخطة عمدًا

- إرسال التعديلات إلى منصّات المتاجر (D16).
- التوزيع الدوري التلقائي (D13).
- الاتصال عبر VoIP وتسجيل المكالمات.
- شركات توصيل إضافية (مفتوحة من قبل، تحتاج اتفاقيات).
