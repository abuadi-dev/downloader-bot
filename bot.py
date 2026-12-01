import os, re, time, glob, shutil, asyncio, tempfile
import yt_dlp
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters

TOKEN = os.environ["BOT_TOKEN"]
MAX_MB = 50
PER_HOUR = 5
URL_RE = re.compile(r"https?://\S+")
sem = asyncio.Semaphore(1)  # one download at a time (free host is small)
hits = {}

def allowed(uid):
    now = time.time()
    h = [t for t in hits.get(uid, []) if now - t < 3600]
    if len(h) >= PER_HOUR:
        hits[uid] = h
        return False
    h.append(now); hits[uid] = h
    return True

def download(url, d):
    opts = {
        "outtmpl": os.path.join(d, "v.%(ext)s"),
        "format": f"best[filesize<{MAX_MB}M]/best[filesize_approx<{MAX_MB}M]/worst[ext=mp4]/worst",
        "merge_output_format": "mp4",
        "noplaylist": True, "quiet": True, "no_warnings": True,
        "max_filesize": MAX_MB * 1024 * 1024,
        "socket_timeout": 20, "retries": 2,
    }
    with yt_dlp.YoutubeDL(opts) as y:
        y.download([url])
    files = glob.glob(os.path.join(d, "v.*"))
    return files[0] if files else None

async def start(u: Update, c: ContextTypes.DEFAULT_TYPE):
    await u.message.reply_text(
        "ابعتلي رابط فيديو (تيك توك، تويتر/X، فيسبوك، يوتيوب...) وبرجعلك الفيديو.\n"
        "الحد 50 ميجا، و5 فيديوهات بالساعة. بعض الروابط ممكن تفشل.\n"
        "للاستخدام الشخصي، واحترم حقوق أصحاب المحتوى.")

async def handle(u: Update, c: ContextTypes.DEFAULT_TYPE):
    m = URL_RE.search(u.message.text or "")
    if not m:
        await u.message.reply_text("ابعتلي رابط فيديو.")
        return
    if not allowed(u.effective_user.id):
        await u.message.reply_text("وصلت الحد (5 بالساعة). جرب بعد شوي.")
        return
    msg = await u.message.reply_text("⏳ عم أنزّل...")
    d = tempfile.mkdtemp()
    try:
        async with sem:
            path = await asyncio.get_running_loop().run_in_executor(None, download, m.group(0), d)
        if not path or os.path.getsize(path) > MAX_MB * 1024 * 1024:
            await msg.edit_text("الفيديو أكبر من 50 ميجا أو ما قدرت أنزله.")
            return
        with open(path, "rb") as f:
            await u.message.reply_video(f, supports_streaming=True, read_timeout=120, write_timeout=120)
        await msg.delete()
    except Exception as e:
        err = str(e).lower()
        if "sign in" in err or "bot" in err or "login" in err or "cookies" in err:
            t = "الموقع حاجب التحميل من السيرفر (بدو تسجيل دخول). جرب رابط ثاني."
        elif "larger than" in err or "max-filesize" in err:
            t = "الفيديو أكبر من 50 ميجا."
        else:
            t = "ما قدرت أنزّل هالرابط. تأكد إنه عام وجرب مرة ثانية."
        await msg.edit_text(t)
    finally:
        shutil.rmtree(d, ignore_errors=True)

def main():
    app = Application.builder().token(TOKEN).concurrent_updates(True).build()
    app.add_handler(CommandHandler(["start", "help"], start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle))
    port = int(os.environ.get("PORT", "10000"))
    base = os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("WEBHOOK_URL")
    if base:  # webhook mode: Telegram wakes the free host when a message arrives
        app.run_webhook(listen="0.0.0.0", port=port, url_path=TOKEN,
                        webhook_url=f"{base.rstrip('/')}/{TOKEN}", drop_pending_updates=False)
    else:  # polling mode (local PC)
        app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
