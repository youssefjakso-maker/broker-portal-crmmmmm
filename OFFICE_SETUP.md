# إعداد مكتب Broker Portal

## 1. التثبيت
- ثبّت Python 3.10+ (فعّل "Add python.exe to PATH").
- فك ضغط `Broker_Portal_Release_YYYYMMDD.zip` في `C:\BrokerPortal`.
- شغّل `start_office.bat` مرة (ينشئ `.venv` ويحمّل الحزم ويشغّل التطبيق في حلقة).
  `run_office.bat` يفترض أن `.venv` موجود بالفعل — لا تستخدمه لأول تثبيت.

## 2. أول دخول
- افتح `http://<IP-المكتب>:5000`
- سجّل دخول `admin@local` بكلمة المرور المؤقتة (one-time password) اللي بتتطبع على الشاشة عند أول تشغيل وبتتحفظ في `data/.admin_password_once` — وسيُطلب تغييرها عند أول دخول. (لو حابب تختارها بنفسك، حدّد `BROKER_PORTAL_ADMIN_PASSWORD` قبل أول تشغيل.)
- أنشئ حسابات السماسرة من "Data Management → Create broker account".

## 3. البيانات
- ارفع ملف Excel من "Data Management → Upload as Draft"، ثم "Publish".
- يمكن إضافة مشاريع/وحدات يدوياً.

## 4. الشبكة
- امنح الجهاز IP ثابتاً (Static IP).
- افتح منفذ 5000 في Windows Firewall لشبكة Private فقط:
  `netsh advfirewall firewall add rule name="BrokerPortal" dir=in action=allow protocol=tcp localport=5000 profile=private`
- لا تفتح المنفذ على الإنترنت. للوصول عن بعد استخدم VPN.

## 5. منع السليب
- إعدادات الطاقة: "Never sleep" عند التوصيل بالكهرباء.

## 6. تشغيل تلقائي عند الإقلاع
```
schtasks /create /tn "BrokerPortal" /tr "C:\BrokerPortal\run_office.bat" /sc onlogon /rl highest /f
```

## 7. نسخ احتياطي يومي
```
schtasks /create /tn "BrokerPortalBackup" /tr "C:\BrokerPortal\backup_portal.bat" /sc daily /st 02:00 /rl highest /f
```
- النسخ في `data\backups\` (آخر 30 نسخة عبر `backup_portal.py`).
  صفحة الإدارة تعرض حالة نسخة `backup_portal_v18.py` الأحدث (احتفاظ 14 يومًا،
  مجلد `backups` بجانب `data`) — النسختان موجودتان؛ `backup_portal.bat` هو المسار
  المجدول اليومي.
- استرجاع: أوقف التطبيق، انسخ `broker_portal.db` من مجلد النسخة إلى `data\`، شغّل again.

## 8. تحديث النسخة
- أوقف التطبيق، استبدل `app.py` و`portal/` و`portal_i18n.py` و`portal_ai.py`
  و`portal_notifications.py` و`templates/` و`static/` (لا تمس `data\`)،
  شغّل `start_office.bat`.

## 9. إعادة تعيين كلمة مرور الأدمن (على الجهاز المستضيف)
```
.venv\Scripts\python.exe reset_admin_password.py
```

## 10. تنبيهات أمان
- لا تفتح المنفذ 5000 على الإنترنت.
- استخدم VPN للوصول عن بعد.
- احتفظ بنسخ احتياطية خارج الجهاز (USB/سحابة).

## 11. البريد والتذكيرات (Gmail)
- مميزات البريد (روابط إعادة تعيين كلمة المرور، وتذكيرات المتابعة للسمسار والعميل) تُرسل عبر Gmail SMTP (`smtp.gmail.com:587` مع STARTTLS) — لا توجد متغيرات للخادم/المنفذ، فقط هذه المتغيرات:
  - `BROKER_PORTAL_MAIL_USER`: إيميل Gmail اللي بيبعت (إيميل الأدمن مثلًا).
  - `BROKER_PORTAL_MAIL_PASSWORD`: كلمة مرور تطبيق **App Password** من Gmail (16 حرفًا)، **وليس** كلمة مرور الحساب نفسه.
  - `BROKER_PORTAL_MAIL_FROM`: اختياري — عنوان المُرسِل الظاهر؛ الافتراضي هو `BROKER_PORTAL_MAIL_USER`.
  - `BROKER_PORTAL_REMINDER_TOKEN`: سر مشترك لنقطة تشغيل التذكيرات (أدناه)؛ 32 حرفًا على الأقل، مولَّد عشوائيًا.
- لازم يكون الـ feature flag `email` مفعّلًا ومتغيرا البريد مضبوطين، وإلا لن يُرسل أي بريد.

### خطوات App Password
1. فعّل **التحقق بخطوتين (2-Step Verification)** على حساب Gmail المُرسِل (Google Account ← Security).
2. من نفس صفحة Security افتح **App Passwords** (`myaccount.google.com/apppasswords`)، ولّد واحدًا (Mail / Other) وانسخ الكود المكوّن من 16 حرفًا.
3. ضع الكود في `BROKER_PORTAL_MAIL_PASSWORD`. لا تستخدم كلمة مرور الحساب نفسه هنا أبدًا.
4. **تغيير كلمة مرور حساب Gmail يُبطل الـ App Password**: ولّد App Password جديدًا وحدّث `BROKER_PORTAL_MAIL_PASSWORD` بعده، وإلا يتوقف البريد.

### أين تُضبط المتغيرات (تحذير أمني)
- اضبط متغيرات البريد كـ **متغيرات بيئة مستخدم Windows** على جهاز المكتب — عبر `setx` (مثال: `setx BROKER_PORTAL_MAIL_USER "you@gmail.com"`) أو من System Properties ← Environment Variables — وعلى نسخة PythonAnywhere من **تبويب Web** (قسم environment variables).
- **لا تضعها أبدًا في أي ملف داخل الريبو — ولا في `start_office.bat`** لأنه يُدفع إلى GitHub ويُضغط داخل ملف الإصدار. وينطبق نفس الشيء على `BROKER_PORTAL_REMINDER_TOKEN`: ولّده مرة واحدة، واضبط نفس القيمة على المضيف اللي بيخدم النقطة، وشاركه فقط مع اللي هيضبط الـ cron.

### المجدول (الإعداد المعتمد): cron خارجي مجاني
- تذكيرات البريد تُرسل عبر خدمة cron خارجية مجانية (cron-job.org) بتضرب البوابة كل **15 دقيقة**:
  - الرابط: `POST https://jaksoo.pythonanywhere.com/internal/reminders/run`
  - الترويسة: `X-Reminder-Token: <قيمة BROKER_PORTAL_REMINDER_TOKEN>`
  - لا جلسة دخول ولا CSRF — الترويسة هي المصادقة الوحيدة (توكن غلط أو غائب ← 401؛ ولو مفيش توكن مضبوط أصلًا ← 404).
- الـ cron يستهدف **نسخة PythonAnywhere** (النسخة الأونلاين المفضلة). ولو نسخة المكتب بقت هي النسخة الأساسية الحية بعدين، هدف المجدول يتغير تبعًا لذلك.

### البديل المؤقت: بلا مجدول
- من غير cron، تذكيرات البريد ببساطة مش هتتبعت — لكن **التذكير داخل السيستم شغال أصلًا اليوم**: بيتولد بشكل كسول (lazy) عند فتح لوحة المتابعة، فالفريق لسه بيشوف المتابعات المستحقة داخل البوابة.
