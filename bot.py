import os, re, hashlib, time, glob, shutil, asyncio, tempfile, subprocess
import yt_dlp
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, ContextTypes, filters

TOKEN = os.environ["BOT_TOKEN"]
MAX_MB = 50
PER_HOUR = 5
CHANNEL = os.environ.get("CHANNEL", "")  # e.g. @mychannel; empty = no subscription check
WELCOME = """🎬 أهلاً بك في بوت تحميل الفيديوهات!

📥 أرسل رابط الفيديو من أي منصة:
• TikTok
• Instagram
• Facebook
• X (Twitter)
• وغيرها...

🚀 وسنقوم بإرسال الفيديو إليك مباشرة.

⏱️ الحد الأقصى لمدة الفيديو: دقيقتان ونصف."""
MAX_SECONDS = 150
class TooLong(Exception):
    pass
URL_RE = re.compile(r"https?://\S+")
sem = asyncio.Semaphore(1)  # one download at a time (free host is small)
hits = {}
urls = {}  # short key -> url (memory only; callback_data/quote are the restart-proof fallbacks)

def cb_data(url):
    if len(("mp3|" + url).encode()) <= 64:
        return "mp3|" + url
    k = hashlib.sha1(url.encode()).hexdigest()[:12]
    urls[k] = url
    return "mp3#" + k

def source_url(q):
    data = q.data or ""
    if data.startswith("mp3|"):
        return data[4:]
    if data.startswith("mp3#") and data[4:] in urls:
        return urls[data[4:]]
    src = getattr(q.message, "reply_to_message", None)
    m = URL_RE.search(((src.text or src.caption or "") if src else ""))
    return m.group(0) if m else None

def allowed(uid):
    now = time.time()
    h = [t for t in hits.get(uid, []) if now - t < 3600]
    if len(h) >= PER_HOUR:
        hits[uid] = h
        return False
    h.append(now); hits[uid] = h
    return True

def download_audio(url, d):
    opts = {
        "outtmpl": os.path.join(d, "a.%(ext)s"),
        "format": "bestaudio/best",
        "noplaylist": True, "quiet": True, "no_warnings": True,
        "max_filesize": 200 * 1024 * 1024,
        "socket_timeout": 20, "retries": 2,
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "128"}],
    }
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(url, download=False)
        dur = (info or {}).get("duration")
        if dur and dur > MAX_SECONDS:
            raise TooLong()
        y.download([url])
    files = glob.glob(os.path.join(d, "a.mp3"))
    title = ((info or {}).get("title") or "Audio")[:64]
    return (files[0] if files else None), title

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
        info = y.extract_info(url, download=False)
        dur = (info or {}).get("duration")
        if dur and dur > MAX_SECONDS:
            raise TooLong()
        y.download([url])
    files = glob.glob(os.path.join(d, "v.*"))
    if not files:
        return None
    try:  # some sites don't report duration up front: check the real file
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", files[0]],
                             capture_output=True, text=True, timeout=20).stdout.strip()
        if out and float(out) > MAX_SECONDS + 1:
            raise TooLong()
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    return files[0]

async def subscribed(u: Update, c: ContextTypes.DEFAULT_TYPE) -> bool:
    reply = u.callback_query.message.reply_text if u.callback_query else u.message.reply_text
    """True if the user is in CHANNEL (bot must be admin there). Fails closed on any error."""
    if not CHANNEL:
        return True
    try:
        m = await c.bot.get_chat_member(CHANNEL, u.effective_user.id)
        if m.status in ("member", "administrator", "creator", "restricted"):
            return True
    except Exception:
        await reply("تعذّر التحقق من الاشتراك الآن. جرب مرة ثانية بعد شوي.")
        return False
    await reply(
        f"لازم تشترك بالقناة أولاً: {CHANNEL}\nبعد ما تشترك ابعتلي الرابط مرة ثانية.")
    return False

async def start(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not await subscribed(u, c):
        return
    await u.message.reply_text(WELCOME)

async def handle(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not await subscribed(u, c):
        return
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
            await u.message.reply_video(
                f, reply_to_message_id=u.message.message_id, supports_streaming=True, read_timeout=120, write_timeout=120,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("تحويل لصوت MP3", callback_data=cb_data(m.group(0)))]]))
        await msg.delete()
    except TooLong:
        await msg.edit_text("الفيديو أطول من دقيقتين ونصف. أرسل فيديو أقصر.")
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

async def to_mp3(u: Update, c: ContextTypes.DEFAULT_TYPE):
    q = u.callback_query
    await q.answer()
    if not q.message or q.message.chat.type != "private":
        return
    if not await subscribed(u, c):
        return
    url = source_url(q)
    if not url:
        await q.message.reply_text("ما لقيت الرابط الأصلي. ابعت الرابط مرة ثانية.")
        return
    if not allowed(u.effective_user.id):
        await q.message.reply_text("وصلت الحد (5 بالساعة). جرب بعد شوي.")
        return
    msg = await q.message.reply_text("⏳ عم أحوّل لصوت...")
    d = tempfile.mkdtemp()
    try:
        async with sem:
            path, title = await asyncio.get_running_loop().run_in_executor(None, download_audio, url, d)
        if not path or os.path.getsize(path) > MAX_MB * 1024 * 1024:
            await msg.edit_text("ملف الصوت أكبر من 50 ميجا أو ما قدرت أحوّله.")
            return
        with open(path, "rb") as f:
            await q.message.reply_audio(f, caption="@downloadTikTOK2028_BOT", performer="@downloadTikTOK2028_BOT",
                                        title=title, read_timeout=120, write_timeout=120)
        await msg.delete()
    except TooLong:
        await msg.edit_text("الفيديو أطول من دقيقتين ونصف.")
    except Exception:
        await msg.edit_text("ما قدرت أحوّل لصوت. جرب مرة ثانية.")
    finally:
        shutil.rmtree(d, ignore_errors=True)

def main():
    app = Application.builder().token(TOKEN).concurrent_updates(True).build()
    app.add_handler(CommandHandler(["start", "help"], start, filters=filters.ChatType.PRIVATE))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE, handle))
    app.add_handler(CallbackQueryHandler(to_mp3, pattern="^mp3[|#]"))
    port = int(os.environ.get("PORT", "10000"))
    base = os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("WEBHOOK_URL")
    if base:  # webhook mode: Telegram wakes the free host when a message arrives
        app.run_webhook(listen="0.0.0.0", port=port, url_path=TOKEN,
                        webhook_url=f"{base.rstrip('/')}/{TOKEN}", drop_pending_updates=False, bootstrap_retries=5)
    else:  # polling mode (local PC)
        app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
