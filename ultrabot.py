"""
╔══════════════════════════════════════════════════════════════════╗
║           ULTRABOT — Ultra Profesyonel Discord Moderasyon Botu  ║
║  Ses küfür tespiti | Moderasyon | Kapsamlı Log | Anti-Raid       ║
╚══════════════════════════════════════════════════════════════════╝

Kurulum:
  pip install discord.py aiohttp SpeechRecognition pydub gtts
  Ses tespiti için: pip install openai-whisper (opsiyonel, daha doğru)

Çalıştırma:
  python ultrabot.py

.env veya aşağıdaki CONFIG bloğunu doldurun.
"""

import discord
from discord.ext import commands, tasks
from discord import app_commands
import asyncio
import json
import os
import re
import io
import time
import datetime
import logging
import hashlib
import sqlite3
import aiohttp
import traceback
from collections import defaultdict, deque
from typing import Optional, Union
from pathlib import Path

# ─────────────────────────── CONFIG ───────────────────────────────
BOT_TOKEN = "BURAYA_TOKEN_YAZ"           # Bot tokenı
PREFIX    = "!"                           # Prefix
OWNER_IDS = [123456789]                   # Bot sahibinin ID listesi

# Ses kanalı küfür tespiti (SpeechRecognition veya Whisper)
VOICE_MODERATION_ENABLED = True
VOICE_LANGUAGE           = "tr-TR"        # "tr-TR" Türkçe, "en-US" İngilizce

# Küfür listesi (örnek — genişletin)
KUFUR_LISTESI = [
    "orospu", "sik", "göt", "amk", "amına", "oç", "piç", "kahpe",
    "orospu çocuğu", "götveren", "yarrak", "am", "meme", "fuck",
    "shit", "bitch", "ass", "nigga", "faggot",
    # Levenshtein benzerleri için kökler de eklenir
]

# Renk paleti (embed renkleri)
class C:
    RED    = 0xFF3333
    ORANGE = 0xFF8C00
    YELLOW = 0xFFD700
    GREEN  = 0x2ECC71
    BLUE   = 0x3498DB
    PURPLE = 0x9B59B6
    GRAY   = 0x95A5A6
    DARK   = 0x2C2F33
    WHITE  = 0xFFFFFF
    PINK   = 0xFF69B4

# ─────────────────────── LOGGING SETUP ────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.FileHandler("ultrabot.log", encoding="utf-8"),
        logging.StreamHandler()
    ]
)
log = logging.getLogger("UltraBot")

# ─────────────────────── DATABASE SETUP ───────────────────────────
DB_PATH = "ultrabot.db"

def init_db():
    con = sqlite3.connect(DB_PATH)
    cur = con.cursor()

    cur.executescript("""
    CREATE TABLE IF NOT EXISTS guilds (
        guild_id    INTEGER PRIMARY KEY,
        log_channel INTEGER,
        mod_channel INTEGER,
        join_channel INTEGER,
        leave_channel INTEGER,
        voice_log_channel INTEGER,
        mute_role   INTEGER,
        welcome_msg TEXT,
        prefix      TEXT DEFAULT '!'
    );

    CREATE TABLE IF NOT EXISTS warns (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id    INTEGER,
        user_id     INTEGER,
        mod_id      INTEGER,
        reason      TEXT,
        timestamp   TEXT
    );

    CREATE TABLE IF NOT EXISTS bans (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id    INTEGER,
        user_id     INTEGER,
        mod_id      INTEGER,
        reason      TEXT,
        duration    INTEGER,  -- dakika, NULL = kalıcı
        timestamp   TEXT,
        unbanned_at TEXT
    );

    CREATE TABLE IF NOT EXISTS mutes (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id    INTEGER,
        user_id     INTEGER,
        mod_id      INTEGER,
        reason      TEXT,
        duration    INTEGER,
        timestamp   TEXT,
        unmuted_at  TEXT
    );

    CREATE TABLE IF NOT EXISTS message_logs (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id    INTEGER,
        channel_id  INTEGER,
        user_id     INTEGER,
        message_id  INTEGER,
        content     TEXT,
        timestamp   TEXT,
        edited      INTEGER DEFAULT 0,
        deleted     INTEGER DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS voice_logs (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id    INTEGER,
        user_id     INTEGER,
        channel_id  INTEGER,
        action      TEXT,
        timestamp   TEXT
    );

    CREATE TABLE IF NOT EXISTS automod_logs (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id    INTEGER,
        user_id     INTEGER,
        trigger     TEXT,
        action      TEXT,
        content     TEXT,
        timestamp   TEXT
    );

    CREATE TABLE IF NOT EXISTS notes (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id    INTEGER,
        user_id     INTEGER,
        mod_id      INTEGER,
        note        TEXT,
        timestamp   TEXT
    );

    CREATE TABLE IF NOT EXISTS locks (
        guild_id    INTEGER,
        channel_id  INTEGER PRIMARY KEY,
        locked_at   TEXT
    );
    """)

    con.commit()
    con.close()
    log.info("Veritabanı başlatıldı.")

init_db()

# ─────────────────────── HELPERS ──────────────────────────────────

def db():
    return sqlite3.connect(DB_PATH)

def now_iso():
    return datetime.datetime.utcnow().isoformat()

def human_time(seconds: int) -> str:
    if seconds < 60: return f"{seconds}s"
    if seconds < 3600: return f"{seconds//60}dk {seconds%60}s"
    if seconds < 86400: return f"{seconds//3600}s {(seconds%3600)//60}dk"
    return f"{seconds//86400}g {(seconds%86400)//3600}s"

def parse_duration(s: str) -> Optional[int]:
    """'10m', '2h', '1d', '30s' → saniye"""
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
    m = re.fullmatch(r"(\d+)([smhdw])", s.lower())
    if m: return int(m.group(1)) * units[m.group(2)]
    return None

def contains_profanity(text: str) -> Optional[str]:
    text_lower = text.lower()
    for word in KUFUR_LISTESI:
        pattern = r'\b' + re.escape(word) + r'\b'
        if re.search(pattern, text_lower):
            return word
    return None

def get_guild_cfg(guild_id: int) -> dict:
    with db() as con:
        row = con.execute(
            "SELECT * FROM guilds WHERE guild_id=?", (guild_id,)
        ).fetchone()
    if row:
        cols = ["guild_id","log_channel","mod_channel","join_channel",
                "leave_channel","voice_log_channel","mute_role","welcome_msg","prefix"]
        return dict(zip(cols, row))
    return {}

def set_guild_cfg(guild_id: int, **kwargs):
    with db() as con:
        existing = con.execute(
            "SELECT guild_id FROM guilds WHERE guild_id=?", (guild_id,)
        ).fetchone()
        if existing:
            sets = ", ".join(f"{k}=?" for k in kwargs)
            con.execute(
                f"UPDATE guilds SET {sets} WHERE guild_id=?",
                (*kwargs.values(), guild_id)
            )
        else:
            kwargs["guild_id"] = guild_id
            cols = ", ".join(kwargs.keys())
            vals = ", ".join("?" * len(kwargs))
            con.execute(f"INSERT INTO guilds ({cols}) VALUES ({vals})", tuple(kwargs.values()))
        con.commit()

async def get_log_channel(guild: discord.Guild, key: str) -> Optional[discord.TextChannel]:
    cfg = get_guild_cfg(guild.id)
    ch_id = cfg.get(key)
    if ch_id:
        return guild.get_channel(ch_id)
    return None

def mod_embed(title: str, color: int, **fields) -> discord.Embed:
    em = discord.Embed(title=title, color=color,
                       timestamp=datetime.datetime.utcnow())
    em.set_footer(text="UltraBot Moderasyon Sistemi")
    for name, value in fields.items():
        em.add_field(name=name, value=str(value), inline=True)
    return em

# ─────────────────────── ANTI-SPAM ────────────────────────────────
# guild_id → user_id → deque of timestamps
_spam_tracker: dict = defaultdict(lambda: defaultdict(lambda: deque(maxlen=10)))
SPAM_LIMIT    = 5    # 5 mesaj
SPAM_WINDOW   = 5    # 5 saniyede
SPAM_ACTION   = "mute"  # "warn", "mute", "kick", "ban"

# ─────────────────────── ANTI-RAID ────────────────────────────────
# guild_id → deque of join timestamps
_raid_tracker: dict = defaultdict(lambda: deque(maxlen=20))
RAID_THRESHOLD = 10  # 10 kişi
RAID_WINDOW    = 30  # 30 saniyede

# ─────────────────────── VOICE MODERATION ─────────────────────────
# Ses kanalındaki kullanıcıları dinlemek için kayıt buffer'ı
# (discord.py'nin voice_receive özelliği için)
_voice_buffers: dict = {}  # guild_id → {user_id: bytes}

# ─────────────────────── BOT SETUP ────────────────────────────────
intents = discord.Intents.all()

class UltraBot(commands.Bot):
    def __init__(self):
        super().__init__(
            command_prefix=self._get_prefix,
            intents=intents,
            help_command=None,
            case_insensitive=True,
            owner_ids=set(OWNER_IDS),
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name="sunucuyu koruyorum 🛡️"
            ),
            status=discord.Status.online
        )
        self.start_time = time.time()
        self.session: Optional[aiohttp.ClientSession] = None
        self.voice_clients_monitoring: dict = {}

    async def _get_prefix(self, bot, msg: discord.Message):
        if msg.guild:
            cfg = get_guild_cfg(msg.guild.id)
            return cfg.get("prefix") or PREFIX
        return PREFIX

    async def setup_hook(self):
        self.session = aiohttp.ClientSession()
        await self.tree.sync()
        log.info("Slash komutları senkronize edildi.")
        self.tempban_check.start()
        self.tempmute_check.start()
        self.status_rotate.start()

    async def close(self):
        if self.session:
            await self.session.close()
        await super().close()

    async def on_ready(self):
        log.info(f"Bot hazır: {self.user} ({self.user.id})")
        log.info(f"Sunucu sayısı: {len(self.guilds)}")
        for guild in self.guilds:
            with db() as con:
                exists = con.execute(
                    "SELECT guild_id FROM guilds WHERE guild_id=?", (guild.id,)
                ).fetchone()
                if not exists:
                    con.execute(
                        "INSERT OR IGNORE INTO guilds (guild_id) VALUES (?)", (guild.id,)
                    )
                    con.commit()

    # ── Durum rotasyonu ──
    @tasks.loop(minutes=5)
    async def status_rotate(self):
        statuses = [
            discord.Activity(type=discord.ActivityType.watching, name="sunucuyu koruyorum 🛡️"),
            discord.Activity(type=discord.ActivityType.listening, name="moderasyon komutları"),
            discord.Activity(type=discord.ActivityType.watching, name=f"{len(self.guilds)} sunucu"),
        ]
        idx = (int(time.time() / 300)) % len(statuses)
        await self.change_presence(activity=statuses[idx])

    # ── Geçici ban kontrolü ──
    @tasks.loop(minutes=1)
    async def tempban_check(self):
        with db() as con:
            rows = con.execute(
                "SELECT id, guild_id, user_id, duration, timestamp FROM bans "
                "WHERE duration IS NOT NULL AND unbanned_at IS NULL"
            ).fetchall()
        for row in rows:
            ban_id, guild_id, user_id, duration, timestamp = row
            ban_time = datetime.datetime.fromisoformat(timestamp)
            expires  = ban_time + datetime.timedelta(seconds=duration)
            if datetime.datetime.utcnow() >= expires:
                guild = self.get_guild(guild_id)
                if guild:
                    try:
                        user = await self.fetch_user(user_id)
                        await guild.unban(user, reason="Geçici ban süresi doldu")
                        with db() as con:
                            con.execute(
                                "UPDATE bans SET unbanned_at=? WHERE id=?",
                                (now_iso(), ban_id)
                            )
                            con.commit()
                        await self._log(guild, "mod_channel", discord.Embed(
                            title="🔓 Geçici Ban Süresi Doldu",
                            color=C.GREEN,
                            timestamp=datetime.datetime.utcnow()
                        ).add_field(name="Kullanıcı", value=f"{user} (`{user_id}`)"))
                    except Exception as e:
                        log.error(f"Tempban unban hatası: {e}")

    # ── Geçici mute kontrolü ──
    @tasks.loop(minutes=1)
    async def tempmute_check(self):
        with db() as con:
            rows = con.execute(
                "SELECT id, guild_id, user_id, duration, timestamp FROM mutes "
                "WHERE duration IS NOT NULL AND unmuted_at IS NULL"
            ).fetchall()
        for row in rows:
            mute_id, guild_id, user_id, duration, timestamp = row
            mute_time = datetime.datetime.fromisoformat(timestamp)
            expires   = mute_time + datetime.timedelta(seconds=duration)
            if datetime.datetime.utcnow() >= expires:
                guild = self.get_guild(guild_id)
                if guild:
                    member = guild.get_member(user_id)
                    if member:
                        cfg = get_guild_cfg(guild_id)
                        mute_role = guild.get_role(cfg.get("mute_role", 0))
                        if mute_role and mute_role in member.roles:
                            try:
                                await member.remove_roles(mute_role, reason="Geçici mute süresi doldu")
                                with db() as con:
                                    con.execute(
                                        "UPDATE mutes SET unmuted_at=? WHERE id=?",
                                        (now_iso(), mute_id)
                                    )
                                    con.commit()
                            except Exception as e:
                                log.error(f"Tempmute unmute hatası: {e}")

    # ── Yardımcı log gönder ──
    async def _log(self, guild: discord.Guild, channel_key: str, embed: discord.Embed):
        ch = await get_log_channel(guild, channel_key)
        if ch:
            try:
                await ch.send(embed=embed)
            except Exception as e:
                log.warning(f"Log gönderme hatası ({channel_key}): {e}")

bot = UltraBot()

# ═══════════════════════════════════════════════════════════════════
#                        EVENT HANDLERS
# ═══════════════════════════════════════════════════════════════════

# ─── Mesaj gönderildi ─────────────────────────────────────────────
@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        await bot.process_commands(message)
        return

    # Mesajı veritabanına kaydet
    with db() as con:
        con.execute(
            "INSERT INTO message_logs "
            "(guild_id,channel_id,user_id,message_id,content,timestamp) "
            "VALUES (?,?,?,?,?,?)",
            (message.guild.id, message.channel.id, message.author.id,
             message.id, message.content[:2000], now_iso())
        )
        con.commit()

    # Anti-spam kontrol
    tracker = _spam_tracker[message.guild.id][message.author.id]
    tracker.append(time.time())
    recent = [t for t in tracker if time.time() - t < SPAM_WINDOW]
    if len(recent) >= SPAM_LIMIT:
        await _handle_spam(message)
        return

    # Küfür filtresi (metin)
    found = contains_profanity(message.content)
    if found:
        await _handle_profanity(message, found, source="text")
        return

    # Link filtresi (sunucu dışı davet)
    if re.search(r"discord\.gg/\w+", message.content, re.I):
        if not message.author.guild_permissions.manage_guild:
            try:
                await message.delete()
            except Exception:
                pass
            em = discord.Embed(
                title="🔗 Davet Linki Engellendi",
                description=f"{message.author.mention}, sunucu dışı davet linkleri paylaşamazsın.",
                color=C.ORANGE
            )
            warn_msg = await message.channel.send(embed=em, delete_after=8)
            await _do_warn(message.guild, message.author, bot.user,
                           "Sunucu dışı davet linki paylaşımı")
            return

    await bot.process_commands(message)

# ─── Spam işleme ──────────────────────────────────────────────────
async def _handle_spam(message: discord.Message):
    try:
        await message.delete()
    except Exception:
        pass
    member = message.guild.get_member(message.author.id)
    if not member:
        return
    em = discord.Embed(
        title="⚡ Spam Tespit Edildi",
        description=f"{message.author.mention} çok hızlı mesaj atıyor.",
        color=C.RED
    )
    await message.channel.send(embed=em, delete_after=10)

    if SPAM_ACTION == "warn":
        await _do_warn(message.guild, member, bot.user, "Spam")
    elif SPAM_ACTION == "mute":
        await _do_mute(message.guild, member, bot.user, "Spam", 300)  # 5 dk
    elif SPAM_ACTION == "kick":
        await _do_kick(message.guild, member, bot.user, "Spam")
    elif SPAM_ACTION == "ban":
        await _do_ban(message.guild, member, bot.user, "Spam")

    # Log
    em2 = mod_embed("⚡ SPAM TESPİT", C.RED,
                     Kullanıcı=f"{message.author} (`{message.author.id}`)",
                     Kanal=message.channel.mention,
                     Aksiyon=SPAM_ACTION.upper())
    await bot._log(message.guild, "log_channel", em2)
    _spam_tracker[message.guild.id][message.author.id].clear()

# ─── Küfür işleme ─────────────────────────────────────────────────
async def _handle_profanity(message: discord.Message, word: str, source: str = "text"):
    try:
        await message.delete()
    except Exception:
        pass
    member = message.guild.get_member(message.author.id)
    if not member:
        return

    # Warn sayısına göre aksiyon
    with db() as con:
        warn_count = con.execute(
            "SELECT COUNT(*) FROM warns WHERE guild_id=? AND user_id=?",
            (message.guild.id, message.author.id)
        ).fetchone()[0]

    await _do_warn(message.guild, member, bot.user,
                   f"Küfür ({source}): `{word}`")

    action_taken = "Uyarı verildi"
    if warn_count + 1 >= 10:
        await _do_ban(message.guild, member, bot.user,
                      f"Küfür sınırı aşıldı ({warn_count+1} uyarı)")
        action_taken = "BAN"
    elif warn_count + 1 >= 5:
        await _do_mute(message.guild, member, bot.user,
                       f"Küfür ({warn_count+1}. uyarı)", 1800)
        action_taken = "30dk Mute"
    elif warn_count + 1 >= 3:
        await _do_mute(message.guild, member, bot.user,
                       f"Küfür ({warn_count+1}. uyarı)", 300)
        action_taken = "5dk Mute"

    notice = discord.Embed(
        title="🤬 Küfür Tespit Edildi",
        description=f"{message.author.mention}, uygunsuz kelime kullandın.\n"
                    f"Bu davranış kaydedildi ve moderatörlere bildirildi.",
        color=C.RED
    )
    notice.add_field(name="Aksiyon", value=action_taken)
    await message.channel.send(embed=notice, delete_after=10)

    # Mod log
    em = mod_embed("🤬 KÜFÜR TESPİT", C.RED,
                   Kullanıcı=f"{message.author} (`{message.author.id}`)",
                   Kaynak=source.upper(),
                   Kelime=f"`{word}`",
                   Aksiyon=action_taken,
                   Toplam_Uyarı=str(warn_count + 1))
    await bot._log(message.guild, "mod_channel", em)
    await bot._log(message.guild, "log_channel", em)

    with db() as con:
        con.execute(
            "INSERT INTO automod_logs (guild_id,user_id,trigger,action,content,timestamp) "
            "VALUES (?,?,?,?,?,?)",
            (message.guild.id, member.id, f"küfür:{word}", action_taken,
             message.content[:500], now_iso())
        )
        con.commit()

# ─── Mesaj düzenlendi ─────────────────────────────────────────────
@bot.event
async def on_message_edit(before: discord.Message, after: discord.Message):
    if before.author.bot or not before.guild:
        return
    if before.content == after.content:
        return

    with db() as con:
        con.execute(
            "UPDATE message_logs SET content=?, edited=1 WHERE message_id=?",
            (after.content[:2000], after.id)
        )
        con.commit()

    # Küfür kontrolü
    found = contains_profanity(after.content)
    if found:
        await _handle_profanity(after, found, source="edit")
        return

    em = discord.Embed(title="✏️ Mesaj Düzenlendi", color=C.YELLOW,
                       timestamp=datetime.datetime.utcnow())
    em.set_author(name=str(before.author), icon_url=before.author.display_avatar.url)
    em.add_field(name="Kullanıcı", value=f"{before.author.mention} (`{before.author.id}`)", inline=False)
    em.add_field(name="Kanal", value=before.channel.mention, inline=True)
    em.add_field(name="Mesaj ID", value=str(before.id), inline=True)
    em.add_field(name="Önceki", value=before.content[:1000] or "*boş*", inline=False)
    em.add_field(name="Sonraki", value=after.content[:1000] or "*boş*", inline=False)
    em.add_field(name="Mesaja Git", value=f"[Tıkla]({after.jump_url})", inline=False)
    em.set_footer(text="UltraBot Log Sistemi")
    await bot._log(before.guild, "log_channel", em)

# ─── Mesaj silindi ────────────────────────────────────────────────
@bot.event
async def on_message_delete(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    with db() as con:
        con.execute(
            "UPDATE message_logs SET deleted=1 WHERE message_id=?", (message.id,)
        )
        con.commit()

    em = discord.Embed(title="🗑️ Mesaj Silindi", color=C.RED,
                       timestamp=datetime.datetime.utcnow())
    em.set_author(name=str(message.author), icon_url=message.author.display_avatar.url)
    em.add_field(name="Kullanıcı", value=f"{message.author.mention} (`{message.author.id}`)", inline=False)
    em.add_field(name="Kanal", value=message.channel.mention, inline=True)
    em.add_field(name="Mesaj ID", value=str(message.id), inline=True)
    em.add_field(name="İçerik", value=message.content[:1000] or "*boş*", inline=False)
    if message.attachments:
        em.add_field(name="Ekler", value="\n".join(a.url for a in message.attachments), inline=False)
    em.set_footer(text="UltraBot Log Sistemi")
    await bot._log(message.guild, "log_channel", em)

# ─── Toplu mesaj silme ────────────────────────────────────────────
@bot.event
async def on_bulk_message_delete(messages):
    if not messages or not messages[0].guild:
        return
    guild = messages[0].guild
    em = discord.Embed(title="🗑️ Toplu Mesaj Silme", color=C.RED,
                       timestamp=datetime.datetime.utcnow())
    em.add_field(name="Silinen Mesaj Sayısı", value=str(len(messages)))
    em.add_field(name="Kanal", value=messages[0].channel.mention)
    em.set_footer(text="UltraBot Log Sistemi")
    await bot._log(guild, "log_channel", em)

# ─── Üye katıldı ──────────────────────────────────────────────────
@bot.event
async def on_member_join(member: discord.Member):
    guild = member.guild

    # Anti-raid
    tracker = _raid_tracker[guild.id]
    tracker.append(time.time())
    recent = [t for t in tracker if time.time() - t < RAID_WINDOW]
    if len(recent) >= RAID_THRESHOLD:
        em = discord.Embed(
            title="🚨 RAID TESPİT EDİLDİ",
            description=f"Son {RAID_WINDOW} saniyede {len(recent)} üye katıldı!\n"
                        "Lütfen sunucuyu koruma moduna alın.",
            color=C.RED,
            timestamp=datetime.datetime.utcnow()
        )
        await bot._log(guild, "mod_channel", em)

    # Hesap yaşı kontrolü (1 günden yeni)
    account_age = datetime.datetime.utcnow() - member.created_at.replace(tzinfo=None)
    if account_age.days < 1:
        em = discord.Embed(
            title="⚠️ Yeni Hesap Tespit Edildi",
            description=f"{member.mention} (`{member.id}`) çok yeni bir hesapla katıldı.",
            color=C.ORANGE,
            timestamp=datetime.datetime.utcnow()
        )
        em.add_field(name="Hesap Oluşturma", value=f"<t:{int(member.created_at.timestamp())}:R>")
        await bot._log(guild, "mod_channel", em)

    # Join log
    em = discord.Embed(
        title="📥 Üye Katıldı",
        description=f"{member.mention} (`{member.id}`) sunucuya katıldı.",
        color=C.GREEN,
        timestamp=datetime.datetime.utcnow()
    )
    em.set_author(name=str(member), icon_url=member.display_avatar.url)
    em.set_thumbnail(url=member.display_avatar.url)
    em.add_field(name="Hesap Oluşturma", value=f"<t:{int(member.created_at.timestamp())}:R>")
    em.add_field(name="Üye Sayısı", value=str(guild.member_count))
    em.set_footer(text="UltraBot Log Sistemi")

    join_ch = await get_log_channel(guild, "join_channel")
    if join_ch:
        await join_ch.send(embed=em)
    await bot._log(guild, "log_channel", em)

    # Karşılama mesajı
    cfg = get_guild_cfg(guild.id)
    welcome = cfg.get("welcome_msg")
    if welcome:
        welcome = welcome.replace("{user}", member.mention).replace(
            "{server}", guild.name).replace("{count}", str(guild.member_count))
        join_ch2 = join_ch or guild.system_channel
        if join_ch2:
            await join_ch2.send(welcome)

# ─── Üye ayrıldı ──────────────────────────────────────────────────
@bot.event
async def on_member_remove(member: discord.Member):
    guild = member.guild
    em = discord.Embed(
        title="📤 Üye Ayrıldı",
        description=f"{member.mention} (`{member.id}`) sunucudan ayrıldı.",
        color=C.GRAY,
        timestamp=datetime.datetime.utcnow()
    )
    em.set_author(name=str(member), icon_url=member.display_avatar.url)
    em.add_field(name="Katılma Tarihi",
                 value=f"<t:{int(member.joined_at.timestamp())}:R>" if member.joined_at else "Bilinmiyor")
    em.add_field(name="Üye Sayısı", value=str(guild.member_count))
    em.add_field(name="Roller",
                 value=", ".join(r.mention for r in member.roles[1:]) or "Yok", inline=False)
    em.set_footer(text="UltraBot Log Sistemi")

    leave_ch = await get_log_channel(guild, "leave_channel")
    if leave_ch:
        await leave_ch.send(embed=em)
    await bot._log(guild, "log_channel", em)

# ─── Üye güncellendi ──────────────────────────────────────────────
@bot.event
async def on_member_update(before: discord.Member, after: discord.Member):
    guild = after.guild
    em = None

    # Rol değişimi
    added_roles   = [r for r in after.roles  if r not in before.roles]
    removed_roles = [r for r in before.roles if r not in after.roles]
    if added_roles or removed_roles:
        em = discord.Embed(title="🔄 Üye Rol Değişimi", color=C.BLUE,
                           timestamp=datetime.datetime.utcnow())
        em.set_author(name=str(after), icon_url=after.display_avatar.url)
        em.add_field(name="Kullanıcı", value=f"{after.mention} (`{after.id}`)", inline=False)
        if added_roles:
            em.add_field(name="➕ Eklenen Roller", value=" ".join(r.mention for r in added_roles))
        if removed_roles:
            em.add_field(name="➖ Çıkarılan Roller", value=" ".join(r.mention for r in removed_roles))

    # Nickname değişimi
    if before.nick != after.nick:
        em = discord.Embed(title="✏️ Nickname Değişimi", color=C.YELLOW,
                           timestamp=datetime.datetime.utcnow())
        em.set_author(name=str(after), icon_url=after.display_avatar.url)
        em.add_field(name="Kullanıcı", value=f"{after.mention} (`{after.id}`)", inline=False)
        em.add_field(name="Önceki Nick", value=before.nick or "*yok*")
        em.add_field(name="Yeni Nick",   value=after.nick  or "*yok*")

    if em:
        em.set_footer(text="UltraBot Log Sistemi")
        await bot._log(guild, "log_channel", em)

# ─── Ses kanalı değişimi ──────────────────────────────────────────
@bot.event
async def on_voice_state_update(member: discord.Member,
                                before: discord.VoiceState,
                                after: discord.VoiceState):
    guild = member.guild

    action = ""
    if before.channel is None and after.channel is not None:
        action = "katıldı"
        em_color = C.GREEN
        title = "🎤 Ses Kanalına Katıldı"
        desc = f"{member.mention} → **{after.channel.name}**"
    elif before.channel is not None and after.channel is None:
        action = "ayrıldı"
        em_color = C.GRAY
        title = "🔇 Ses Kanalından Ayrıldı"
        desc = f"{member.mention} ← **{before.channel.name}**"
    elif before.channel != after.channel:
        action = "taşındı"
        em_color = C.BLUE
        title = "🔀 Ses Kanalı Değişti"
        desc = f"{member.mention}: **{before.channel.name}** → **{after.channel.name}**"
    elif before.mute != after.mute:
        action = "sunucu_mute"
        em_color = C.ORANGE
        title = "🔇 Sunucu Mute" if after.mute else "🔊 Sunucu Mute Kaldırıldı"
        desc = f"{member.mention}"
    elif before.deaf != after.deaf:
        action = "sunucu_sağır"
        em_color = C.ORANGE
        title = "🔕 Sunucu Sağır" if after.deaf else "🔔 Sunucu Sağır Kaldırıldı"
        desc = f"{member.mention}"
    else:
        return

    with db() as con:
        con.execute(
            "INSERT INTO voice_logs (guild_id,user_id,channel_id,action,timestamp) VALUES (?,?,?,?,?)",
            (guild.id, member.id,
             (after.channel or before.channel).id if (after.channel or before.channel) else 0,
             action, now_iso())
        )
        con.commit()

    em = discord.Embed(title=title, description=desc, color=em_color,
                       timestamp=datetime.datetime.utcnow())
    em.set_author(name=str(member), icon_url=member.display_avatar.url)
    em.add_field(name="Kullanıcı ID", value=str(member.id))
    em.set_footer(text="UltraBot Log Sistemi")
    await bot._log(guild, "voice_log_channel", em)
    await bot._log(guild, "log_channel", em)

# ─── Ban log ──────────────────────────────────────────────────────
@bot.event
async def on_member_ban(guild: discord.Guild, user: Union[discord.Member, discord.User]):
    em = discord.Embed(title="🔨 Üye Banlandı", color=C.RED,
                       timestamp=datetime.datetime.utcnow())
    em.set_author(name=str(user), icon_url=user.display_avatar.url)
    em.add_field(name="Kullanıcı", value=f"{user.mention} (`{user.id}`)", inline=False)

    # Audit log'dan moderatörü bul
    await asyncio.sleep(1)
    try:
        async for entry in guild.audit_logs(limit=1, action=discord.AuditLogAction.ban):
            em.add_field(name="Moderatör", value=str(entry.user))
            em.add_field(name="Neden", value=entry.reason or "Belirtilmedi")
    except Exception:
        pass

    em.set_footer(text="UltraBot Log Sistemi")
    await bot._log(guild, "log_channel", em)

# ─── Unban log ────────────────────────────────────────────────────
@bot.event
async def on_member_unban(guild: discord.Guild, user: discord.User):
    em = discord.Embed(title="🔓 Üye Ban Kaldırıldı", color=C.GREEN,
                       timestamp=datetime.datetime.utcnow())
    em.set_author(name=str(user), icon_url=user.display_avatar.url)
    em.add_field(name="Kullanıcı", value=f"{user.mention} (`{user.id}`)", inline=False)
    em.set_footer(text="UltraBot Log Sistemi")
    await bot._log(guild, "log_channel", em)

# ─── Kanal oluşturma/silme/güncelleme ─────────────────────────────
@bot.event
async def on_guild_channel_create(channel):
    em = discord.Embed(title="📢 Kanal Oluşturuldu", color=C.GREEN,
                       timestamp=datetime.datetime.utcnow())
    em.add_field(name="Kanal", value=f"{channel.mention} (`{channel.id}`)")
    em.add_field(name="Tür", value=str(channel.type))
    em.set_footer(text="UltraBot Log Sistemi")
    await bot._log(channel.guild, "log_channel", em)

@bot.event
async def on_guild_channel_delete(channel):
    em = discord.Embed(title="🗑️ Kanal Silindi", color=C.RED,
                       timestamp=datetime.datetime.utcnow())
    em.add_field(name="Kanal Adı", value=channel.name)
    em.add_field(name="Kanal ID", value=str(channel.id))
    em.set_footer(text="UltraBot Log Sistemi")
    await bot._log(channel.guild, "log_channel", em)

@bot.event
async def on_guild_channel_update(before, after):
    if before.name != after.name:
        em = discord.Embed(title="✏️ Kanal Adı Değişti", color=C.YELLOW,
                           timestamp=datetime.datetime.utcnow())
        em.add_field(name="Önceki", value=before.name)
        em.add_field(name="Sonraki", value=after.name)
        em.add_field(name="Kanal", value=after.mention)
        em.set_footer(text="UltraBot Log Sistemi")
        await bot._log(after.guild, "log_channel", em)

# ─── Rol değişimleri ──────────────────────────────────────────────
@bot.event
async def on_guild_role_create(role):
    em = discord.Embed(title="🎭 Rol Oluşturuldu", color=C.GREEN,
                       timestamp=datetime.datetime.utcnow())
    em.add_field(name="Rol", value=f"{role.mention} (`{role.id}`)")
    em.set_footer(text="UltraBot Log Sistemi")
    await bot._log(role.guild, "log_channel", em)

@bot.event
async def on_guild_role_delete(role):
    em = discord.Embed(title="🗑️ Rol Silindi", color=C.RED,
                       timestamp=datetime.datetime.utcnow())
    em.add_field(name="Rol Adı", value=role.name)
    em.add_field(name="Rol ID", value=str(role.id))
    em.set_footer(text="UltraBot Log Sistemi")
    await bot._log(role.guild, "log_channel", em)

# ─── Hata yönetimi ────────────────────────────────────────────────
@bot.event
async def on_command_error(ctx: commands.Context, error):
    if isinstance(error, commands.MissingPermissions):
        em = discord.Embed(title="❌ Yetki Yok",
                           description="Bu komutu kullanmak için gerekli yetkilere sahip değilsin.",
                           color=C.RED)
        await ctx.send(embed=em, delete_after=8)
    elif isinstance(error, commands.MissingRequiredArgument):
        em = discord.Embed(title="❓ Eksik Argüman",
                           description=f"Kullanım: `{ctx.prefix}{ctx.command.name} {ctx.command.signature}`",
                           color=C.ORANGE)
        await ctx.send(embed=em, delete_after=8)
    elif isinstance(error, commands.CommandNotFound):
        pass
    elif isinstance(error, commands.BotMissingPermissions):
        em = discord.Embed(title="❌ Bot Yetkisi Yok",
                           description="Botun bu işlemi yapabilmesi için daha fazla yetkiye ihtiyacı var.",
                           color=C.RED)
        await ctx.send(embed=em, delete_after=8)
    elif isinstance(error, commands.MemberNotFound):
        em = discord.Embed(title="❌ Üye Bulunamadı",
                           description="Belirtilen üye bulunamadı.",
                           color=C.RED)
        await ctx.send(embed=em, delete_after=8)
    else:
        em = discord.Embed(title="💥 Hata",
                           description=f"```{str(error)[:1000]}```",
                           color=C.RED)
        await ctx.send(embed=em, delete_after=10)
        log.error(f"Komut hatası ({ctx.command}): {traceback.format_exc()}")

# ═══════════════════════════════════════════════════════════════════
#                    MODERAsyon FONKSİYONLARI
# ═══════════════════════════════════════════════════════════════════

async def _do_warn(guild: discord.Guild, member: discord.Member,
                   mod: discord.Member, reason: str):
    with db() as con:
        con.execute(
            "INSERT INTO warns (guild_id,user_id,mod_id,reason,timestamp) VALUES (?,?,?,?,?)",
            (guild.id, member.id, mod.id if mod else 0, reason, now_iso())
        )
        con.commit()

async def _do_kick(guild: discord.Guild, member: discord.Member,
                   mod: discord.Member, reason: str):
    try:
        await member.send(
            embed=discord.Embed(
                title=f"👢 {guild.name} sunucusundan atıldın",
                description=f"**Neden:** {reason}",
                color=C.RED
            )
        )
    except Exception:
        pass
    await member.kick(reason=f"[{mod}] {reason}")

async def _do_ban(guild: discord.Guild, member: discord.Member,
                  mod: discord.Member, reason: str, duration: int = None):
    with db() as con:
        con.execute(
            "INSERT INTO bans (guild_id,user_id,mod_id,reason,duration,timestamp) VALUES (?,?,?,?,?,?)",
            (guild.id, member.id, mod.id if mod else 0,
             reason, duration, now_iso())
        )
        con.commit()
    try:
        dur_str = human_time(duration) if duration else "Kalıcı"
        await member.send(
            embed=discord.Embed(
                title=f"🔨 {guild.name} sunucusundan banlandın",
                description=f"**Neden:** {reason}\n**Süre:** {dur_str}",
                color=C.RED
            )
        )
    except Exception:
        pass
    await guild.ban(member, reason=f"[{mod}] {reason}", delete_message_days=0)

async def _do_mute(guild: discord.Guild, member: discord.Member,
                   mod: discord.Member, reason: str, duration: int = None):
    cfg = get_guild_cfg(guild.id)
    mute_role = guild.get_role(cfg.get("mute_role", 0))
    if not mute_role:
        # Otomatik mute rolü oluştur
        mute_role = await guild.create_role(name="Muted", color=discord.Color.dark_gray())
        for ch in guild.channels:
            try:
                await ch.set_permissions(mute_role, send_messages=False,
                                          speak=False, add_reactions=False)
            except Exception:
                pass
        set_guild_cfg(guild.id, mute_role=mute_role.id)

    await member.add_roles(mute_role, reason=f"[{mod}] {reason}")
    with db() as con:
        con.execute(
            "INSERT INTO mutes (guild_id,user_id,mod_id,reason,duration,timestamp) VALUES (?,?,?,?,?,?)",
            (guild.id, member.id, mod.id if mod else 0, reason, duration, now_iso())
        )
        con.commit()

# ═══════════════════════════════════════════════════════════════════
#                    MODERAsyon KOMUTLARI
# ═══════════════════════════════════════════════════════════════════

def has_mod_perms():
    async def predicate(ctx):
        return (ctx.author.guild_permissions.manage_messages or
                ctx.author.id in OWNER_IDS)
    return commands.check(predicate)

def has_admin_perms():
    async def predicate(ctx):
        return (ctx.author.guild_permissions.administrator or
                ctx.author.id in OWNER_IDS)
    return commands.check(predicate)

# ─── !warn ────────────────────────────────────────────────────────
@bot.command(name="warn", aliases=["uyar"])
@has_mod_perms()
async def cmd_warn(ctx, member: discord.Member, *, reason: str = "Belirtilmedi"):
    if member.top_role >= ctx.author.top_role and ctx.author.id not in OWNER_IDS:
        return await ctx.send("❌ Bu üyeyi uyaramazsın (rol hiyerarşisi).")
    await _do_warn(ctx.guild, member, ctx.author, reason)
    with db() as con:
        count = con.execute(
            "SELECT COUNT(*) FROM warns WHERE guild_id=? AND user_id=?",
            (ctx.guild.id, member.id)
        ).fetchone()[0]
    em = mod_embed("⚠️ Uyarı Verildi", C.ORANGE,
                   Kullanıcı=f"{member} (`{member.id}`)",
                   Moderatör=str(ctx.author),
                   Neden=reason,
                   Toplam_Uyarı=str(count))
    await ctx.send(embed=em)
    try:
        await member.send(embed=discord.Embed(
            title=f"⚠️ {ctx.guild.name} - Uyarı Aldın",
            description=f"**Neden:** {reason}\n**Toplam Uyarı:** {count}",
            color=C.ORANGE
        ))
    except Exception:
        pass
    await bot._log(ctx.guild, "mod_channel", em)

# ─── !warns ───────────────────────────────────────────────────────
@bot.command(name="warns", aliases=["uyarılar"])
@has_mod_perms()
async def cmd_warns(ctx, member: discord.Member):
    with db() as con:
        rows = con.execute(
            "SELECT id, mod_id, reason, timestamp FROM warns "
            "WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 20",
            (ctx.guild.id, member.id)
        ).fetchall()
    if not rows:
        return await ctx.send(f"ℹ️ **{member}** hiç uyarı almamış.")
    em = discord.Embed(title=f"⚠️ {member} — Uyarıları", color=C.ORANGE)
    em.set_thumbnail(url=member.display_avatar.url)
    for warn_id, mod_id, reason, timestamp in rows[:10]:
        mod = ctx.guild.get_member(mod_id) or f"ID:{mod_id}"
        em.add_field(
            name=f"#{warn_id} — {timestamp[:10]}",
            value=f"**Mod:** {mod}\n**Neden:** {reason}",
            inline=False
        )
    em.set_footer(text=f"Toplam {len(rows)} uyarı")
    await ctx.send(embed=em)

# ─── !delwarn ─────────────────────────────────────────────────────
@bot.command(name="delwarn", aliases=["uyarsil"])
@has_mod_perms()
async def cmd_delwarn(ctx, warn_id: int):
    with db() as con:
        row = con.execute(
            "SELECT user_id FROM warns WHERE id=? AND guild_id=?",
            (warn_id, ctx.guild.id)
        ).fetchone()
        if not row:
            return await ctx.send("❌ Böyle bir uyarı bulunamadı.")
        con.execute("DELETE FROM warns WHERE id=?", (warn_id,))
        con.commit()
    await ctx.send(f"✅ `#{warn_id}` numaralı uyarı silindi.")

# ─── !clearwarns ──────────────────────────────────────────────────
@bot.command(name="clearwarns", aliases=["uyartemizle"])
@has_admin_perms()
async def cmd_clearwarns(ctx, member: discord.Member):
    with db() as con:
        con.execute(
            "DELETE FROM warns WHERE guild_id=? AND user_id=?",
            (ctx.guild.id, member.id)
        )
        con.commit()
    await ctx.send(f"✅ **{member}** adlı üyenin tüm uyarıları temizlendi.")

# ─── !kick ────────────────────────────────────────────────────────
@bot.command(name="kick", aliases=["at"])
@commands.has_permissions(kick_members=True)
async def cmd_kick(ctx, member: discord.Member, *, reason: str = "Belirtilmedi"):
    if member.top_role >= ctx.author.top_role and ctx.author.id not in OWNER_IDS:
        return await ctx.send("❌ Bu üyeyi atamazsın (rol hiyerarşisi).")
    await _do_kick(ctx.guild, member, ctx.author, reason)
    em = mod_embed("👢 Üye Atıldı", C.ORANGE,
                   Kullanıcı=f"{member} (`{member.id}`)",
                   Moderatör=str(ctx.author),
                   Neden=reason)
    await ctx.send(embed=em)
    await bot._log(ctx.guild, "mod_channel", em)

# ─── !ban ─────────────────────────────────────────────────────────
@bot.command(name="ban")
@commands.has_permissions(ban_members=True)
async def cmd_ban(ctx, member: discord.Member, *, reason: str = "Belirtilmedi"):
    if member.top_role >= ctx.author.top_role and ctx.author.id not in OWNER_IDS:
        return await ctx.send("❌ Bu üyeyi banlayamazsın (rol hiyerarşisi).")
    await _do_ban(ctx.guild, member, ctx.author, reason)
    em = mod_embed("🔨 Üye Banlandı", C.RED,
                   Kullanıcı=f"{member} (`{member.id}`)",
                   Moderatör=str(ctx.author),
                   Süre="Kalıcı",
                   Neden=reason)
    await ctx.send(embed=em)
    await bot._log(ctx.guild, "mod_channel", em)

# ─── !tempban ─────────────────────────────────────────────────────
@bot.command(name="tempban", aliases=["geçicibanla"])
@commands.has_permissions(ban_members=True)
async def cmd_tempban(ctx, member: discord.Member, duration: str, *, reason: str = "Belirtilmedi"):
    secs = parse_duration(duration)
    if not secs:
        return await ctx.send("❌ Geçersiz süre. Örnek: `10m`, `2h`, `1d`")
    await _do_ban(ctx.guild, member, ctx.author, reason, duration=secs)
    em = mod_embed("⏳ Geçici Ban", C.RED,
                   Kullanıcı=f"{member} (`{member.id}`)",
                   Moderatör=str(ctx.author),
                   Süre=human_time(secs),
                   Neden=reason)
    await ctx.send(embed=em)
    await bot._log(ctx.guild, "mod_channel", em)

# ─── !unban ───────────────────────────────────────────────────────
@bot.command(name="unban", aliases=["yasağıkaldır"])
@commands.has_permissions(ban_members=True)
async def cmd_unban(ctx, user_id: int, *, reason: str = "Belirtilmedi"):
    try:
        user = await bot.fetch_user(user_id)
        await ctx.guild.unban(user, reason=f"[{ctx.author}] {reason}")
        with db() as con:
            con.execute(
                "UPDATE bans SET unbanned_at=? WHERE guild_id=? AND user_id=? AND unbanned_at IS NULL",
                (now_iso(), ctx.guild.id, user_id)
            )
            con.commit()
        em = mod_embed("🔓 Ban Kaldırıldı", C.GREEN,
                       Kullanıcı=f"{user} (`{user_id}`)",
                       Moderatör=str(ctx.author),
                       Neden=reason)
        await ctx.send(embed=em)
        await bot._log(ctx.guild, "mod_channel", em)
    except discord.NotFound:
        await ctx.send("❌ Bu kullanıcı banlı değil veya bulunamadı.")

# ─── !mute ────────────────────────────────────────────────────────
@bot.command(name="mute", aliases=["sustur"])
@has_mod_perms()
async def cmd_mute(ctx, member: discord.Member, *, reason: str = "Belirtilmedi"):
    await _do_mute(ctx.guild, member, ctx.author, reason)
    em = mod_embed("🔇 Üye Susturuldu", C.ORANGE,
                   Kullanıcı=f"{member} (`{member.id}`)",
                   Moderatör=str(ctx.author),
                   Süre="Kalıcı",
                   Neden=reason)
    await ctx.send(embed=em)
    await bot._log(ctx.guild, "mod_channel", em)

# ─── !tempmute ────────────────────────────────────────────────────
@bot.command(name="tempmute", aliases=["geçicisustur"])
@has_mod_perms()
async def cmd_tempmute(ctx, member: discord.Member, duration: str, *, reason: str = "Belirtilmedi"):
    secs = parse_duration(duration)
    if not secs:
        return await ctx.send("❌ Geçersiz süre. Örnek: `10m`, `2h`, `1d`")
    await _do_mute(ctx.guild, member, ctx.author, reason, duration=secs)
    em = mod_embed("⏳ Geçici Mute", C.ORANGE,
                   Kullanıcı=f"{member} (`{member.id}`)",
                   Moderatör=str(ctx.author),
                   Süre=human_time(secs),
                   Neden=reason)
    await ctx.send(embed=em)
    await bot._log(ctx.guild, "mod_channel", em)

# ─── !unmute ──────────────────────────────────────────────────────
@bot.command(name="unmute", aliases=["susturmakaldır"])
@has_mod_perms()
async def cmd_unmute(ctx, member: discord.Member, *, reason: str = "Belirtilmedi"):
    cfg = get_guild_cfg(ctx.guild.id)
    mute_role = ctx.guild.get_role(cfg.get("mute_role", 0))
    if not mute_role or mute_role not in member.roles:
        return await ctx.send("ℹ️ Bu üye zaten susturulmuş değil.")
    await member.remove_roles(mute_role, reason=f"[{ctx.author}] {reason}")
    with db() as con:
        con.execute(
            "UPDATE mutes SET unmuted_at=? WHERE guild_id=? AND user_id=? AND unmuted_at IS NULL",
            (now_iso(), ctx.guild.id, member.id)
        )
        con.commit()
    em = mod_embed("🔊 Susturma Kaldırıldı", C.GREEN,
                   Kullanıcı=f"{member} (`{member.id}`)",
                   Moderatör=str(ctx.author),
                   Neden=reason)
    await ctx.send(embed=em)
    await bot._log(ctx.guild, "mod_channel", em)

# ─── !timeout ─────────────────────────────────────────────────────
@bot.command(name="timeout", aliases=["zaman"])
@has_mod_perms()
async def cmd_timeout(ctx, member: discord.Member, duration: str, *, reason: str = "Belirtilmedi"):
    secs = parse_duration(duration)
    if not secs or secs > 86400 * 28:
        return await ctx.send("❌ Geçersiz süre. Maks 28 gün.")
    until = discord.utils.utcnow() + datetime.timedelta(seconds=secs)
    await member.timeout(until, reason=f"[{ctx.author}] {reason}")
    em = mod_embed("⏱️ Timeout Uygulandı", C.ORANGE,
                   Kullanıcı=f"{member} (`{member.id}`)",
                   Moderatör=str(ctx.author),
                   Süre=human_time(secs),
                   Neden=reason)
    await ctx.send(embed=em)
    await bot._log(ctx.guild, "mod_channel", em)

# ─── !purge ───────────────────────────────────────────────────────
@bot.command(name="purge", aliases=["temizle", "clear"])
@commands.has_permissions(manage_messages=True)
async def cmd_purge(ctx, amount: int = 10, member: Optional[discord.Member] = None):
    await ctx.message.delete()
    if amount < 1 or amount > 500:
        return await ctx.send("❌ 1-500 arası bir sayı gir.", delete_after=5)
    def check(m):
        return member is None or m.author == member
    deleted = await ctx.channel.purge(limit=amount, check=check)
    em = discord.Embed(
        title="🧹 Mesajlar Temizlendi",
        description=f"**{len(deleted)}** mesaj silindi.",
        color=C.GREEN
    )
    if member:
        em.add_field(name="Filtre", value=str(member))
    em.add_field(name="Moderatör", value=str(ctx.author))
    em.add_field(name="Kanal", value=ctx.channel.mention)
    await ctx.send(embed=em, delete_after=5)
    await bot._log(ctx.guild, "log_channel", em)

# ─── !slowmode ────────────────────────────────────────────────────
@bot.command(name="slowmode", aliases=["yavaş"])
@has_mod_perms()
async def cmd_slowmode(ctx, seconds: int = 0):
    await ctx.channel.edit(slowmode_delay=seconds)
    if seconds == 0:
        await ctx.send("✅ Yavaş mod kapatıldı.")
    else:
        await ctx.send(f"✅ Yavaş mod ayarlandı: `{seconds}` saniye.")

# ─── !lock / !unlock ──────────────────────────────────────────────
@bot.command(name="lock", aliases=["kilitle"])
@has_mod_perms()
async def cmd_lock(ctx, channel: discord.TextChannel = None):
    channel = channel or ctx.channel
    await channel.set_permissions(ctx.guild.default_role, send_messages=False)
    with db() as con:
        con.execute(
            "INSERT OR REPLACE INTO locks (guild_id,channel_id,locked_at) VALUES (?,?,?)",
            (ctx.guild.id, channel.id, now_iso())
        )
        con.commit()
    em = discord.Embed(title="🔒 Kanal Kilitlendi",
                       description=f"{channel.mention} kilitlendi.",
                       color=C.RED)
    em.add_field(name="Moderatör", value=str(ctx.author))
    await ctx.send(embed=em)
    await bot._log(ctx.guild, "log_channel", em)

@bot.command(name="unlock", aliases=["kilidaç"])
@has_mod_perms()
async def cmd_unlock(ctx, channel: discord.TextChannel = None):
    channel = channel or ctx.channel
    await channel.set_permissions(ctx.guild.default_role, send_messages=None)
    with db() as con:
        con.execute(
            "DELETE FROM locks WHERE guild_id=? AND channel_id=?",
            (ctx.guild.id, channel.id)
        )
        con.commit()
    em = discord.Embed(title="🔓 Kanal Kilidi Açıldı",
                       description=f"{channel.mention} kilidi açıldı.",
                       color=C.GREEN)
    em.add_field(name="Moderatör", value=str(ctx.author))
    await ctx.send(embed=em)
    await bot._log(ctx.guild, "log_channel", em)

# ─── !nick ────────────────────────────────────────────────────────
@bot.command(name="nick", aliases=["takmaad"])
@has_mod_perms()
async def cmd_nick(ctx, member: discord.Member, *, new_nick: str = None):
    old_nick = member.nick or member.name
    await member.edit(nick=new_nick)
    em = mod_embed("✏️ Nickname Değiştirildi", C.YELLOW,
                   Kullanıcı=f"{member} (`{member.id}`)",
                   Eski=old_nick,
                   Yeni=new_nick or "Sıfırlandı")
    await ctx.send(embed=em)

# ─── !note ────────────────────────────────────────────────────────
@bot.command(name="note", aliases=["not"])
@has_mod_perms()
async def cmd_note(ctx, member: discord.Member, *, note: str):
    with db() as con:
        con.execute(
            "INSERT INTO notes (guild_id,user_id,mod_id,note,timestamp) VALUES (?,?,?,?,?)",
            (ctx.guild.id, member.id, ctx.author.id, note, now_iso())
        )
        con.commit()
    await ctx.send(f"📝 **{member}** için not kaydedildi.")

@bot.command(name="notes", aliases=["notlar"])
@has_mod_perms()
async def cmd_notes(ctx, member: discord.Member):
    with db() as con:
        rows = con.execute(
            "SELECT note, mod_id, timestamp FROM notes WHERE guild_id=? AND user_id=?",
            (ctx.guild.id, member.id)
        ).fetchall()
    if not rows:
        return await ctx.send(f"ℹ️ **{member}** için kayıtlı not yok.")
    em = discord.Embed(title=f"📝 {member} — Notlar", color=C.BLUE)
    for note, mod_id, ts in rows:
        mod = ctx.guild.get_member(mod_id) or f"ID:{mod_id}"
        em.add_field(name=f"{ts[:10]} — {mod}", value=note, inline=False)
    await ctx.send(embed=em)

# ─── !userinfo ────────────────────────────────────────────────────
@bot.command(name="userinfo", aliases=["kullanıcıbilgi", "ui"])
async def cmd_userinfo(ctx, member: discord.Member = None):
    member = member or ctx.author
    with db() as con:
        warn_count = con.execute(
            "SELECT COUNT(*) FROM warns WHERE guild_id=? AND user_id=?",
            (ctx.guild.id, member.id)
        ).fetchone()[0]
        ban_count = con.execute(
            "SELECT COUNT(*) FROM bans WHERE guild_id=? AND user_id=?",
            (ctx.guild.id, member.id)
        ).fetchone()[0]

    em = discord.Embed(title=f"👤 {member}", color=member.color,
                       timestamp=datetime.datetime.utcnow())
    em.set_thumbnail(url=member.display_avatar.url)
    em.add_field(name="Kullanıcı ID", value=str(member.id), inline=True)
    em.add_field(name="Nickname", value=member.nick or "Yok", inline=True)
    em.add_field(name="Bot", value="✅" if member.bot else "❌", inline=True)
    em.add_field(name="Hesap Oluşturma",
                 value=f"<t:{int(member.created_at.timestamp())}:F>", inline=True)
    em.add_field(name="Sunucuya Katılma",
                 value=f"<t:{int(member.joined_at.timestamp())}:F>" if member.joined_at else "?",
                 inline=True)
    em.add_field(name="En Yüksek Rol", value=member.top_role.mention, inline=True)
    em.add_field(name="Uyarı Sayısı", value=str(warn_count), inline=True)
    em.add_field(name="Ban Geçmişi", value=str(ban_count), inline=True)
    roles = [r.mention for r in member.roles[1:]]
    em.add_field(name=f"Roller ({len(roles)})",
                 value=" ".join(roles[:10]) or "Yok", inline=False)
    em.set_footer(text="UltraBot Kullanıcı Bilgisi")
    await ctx.send(embed=em)

# ─── !serverinfo ──────────────────────────────────────────────────
@bot.command(name="serverinfo", aliases=["sunucubilgi", "si"])
async def cmd_serverinfo(ctx):
    guild = ctx.guild
    em = discord.Embed(title=f"🏠 {guild.name}", color=C.BLUE,
                       timestamp=datetime.datetime.utcnow())
    if guild.icon:
        em.set_thumbnail(url=guild.icon.url)
    em.add_field(name="Sunucu ID", value=str(guild.id))
    em.add_field(name="Sahip", value=guild.owner.mention if guild.owner else "?")
    em.add_field(name="Üye Sayısı", value=str(guild.member_count))
    em.add_field(name="Bot Sayısı",
                 value=str(sum(1 for m in guild.members if m.bot)))
    em.add_field(name="Metin Kanalı", value=str(len(guild.text_channels)))
    em.add_field(name="Ses Kanalı", value=str(len(guild.voice_channels)))
    em.add_field(name="Rol Sayısı", value=str(len(guild.roles)))
    em.add_field(name="Boost Seviyesi", value=str(guild.premium_tier))
    em.add_field(name="Boost Sayısı", value=str(guild.premium_subscription_count))
    em.add_field(name="Oluşturulma",
                 value=f"<t:{int(guild.created_at.timestamp())}:F>")
    em.add_field(name="Doğrulama Seviyesi", value=str(guild.verification_level))
    em.set_footer(text="UltraBot Sunucu Bilgisi")
    await ctx.send(embed=em)

# ─── !modlogs ─────────────────────────────────────────────────────
@bot.command(name="modlogs", aliases=["modgeçmişi"])
@has_mod_perms()
async def cmd_modlogs(ctx, member: discord.Member):
    with db() as con:
        warns = con.execute(
            "SELECT COUNT(*) FROM warns WHERE guild_id=? AND user_id=?",
            (ctx.guild.id, member.id)
        ).fetchone()[0]
        bans = con.execute(
            "SELECT COUNT(*) FROM bans WHERE guild_id=? AND user_id=?",
            (ctx.guild.id, member.id)
        ).fetchone()[0]
        mutes = con.execute(
            "SELECT COUNT(*) FROM mutes WHERE guild_id=? AND user_id=?",
            (ctx.guild.id, member.id)
        ).fetchone()[0]
        last_warns = con.execute(
            "SELECT reason, timestamp FROM warns WHERE guild_id=? AND user_id=? "
            "ORDER BY id DESC LIMIT 5",
            (ctx.guild.id, member.id)
        ).fetchall()

    em = discord.Embed(title=f"📋 {member} — Moderasyon Geçmişi",
                       color=C.PURPLE, timestamp=datetime.datetime.utcnow())
    em.set_thumbnail(url=member.display_avatar.url)
    em.add_field(name="⚠️ Uyarılar", value=str(warns))
    em.add_field(name="🔇 Muteler", value=str(mutes))
    em.add_field(name="🔨 Banlar",  value=str(bans))
    for reason, ts in last_warns:
        em.add_field(name=f"Son Uyarı — {ts[:10]}", value=reason, inline=False)
    em.set_footer(text="UltraBot Mod Log")
    await ctx.send(embed=em)

# ─── !setup ───────────────────────────────────────────────────────
@bot.command(name="setup", aliases=["kur"])
@has_admin_perms()
async def cmd_setup(ctx,
                    log_ch: discord.TextChannel,
                    mod_ch: discord.TextChannel,
                    voice_ch: discord.TextChannel):
    set_guild_cfg(ctx.guild.id,
                  log_channel=log_ch.id,
                  mod_channel=mod_ch.id,
                  voice_log_channel=voice_ch.id)
    em = discord.Embed(title="✅ Bot Kurulumu Tamamlandı", color=C.GREEN)
    em.add_field(name="📋 Log Kanalı", value=log_ch.mention)
    em.add_field(name="🛡️ Mod Kanalı", value=mod_ch.mention)
    em.add_field(name="🎤 Ses Log Kanalı", value=voice_ch.mention)
    await ctx.send(embed=em)

# ─── !setjoin / !setleave ─────────────────────────────────────────
@bot.command(name="setjoin")
@has_admin_perms()
async def cmd_setjoin(ctx, channel: discord.TextChannel):
    set_guild_cfg(ctx.guild.id, join_channel=channel.id)
    await ctx.send(f"✅ Katılma log kanalı: {channel.mention}")

@bot.command(name="setleave")
@has_admin_perms()
async def cmd_setleave(ctx, channel: discord.TextChannel):
    set_guild_cfg(ctx.guild.id, leave_channel=channel.id)
    await ctx.send(f"✅ Ayrılma log kanalı: {channel.mention}")

# ─── !setwelcome ──────────────────────────────────────────────────
@bot.command(name="setwelcome", aliases=["karşılamaayarla"])
@has_admin_perms()
async def cmd_setwelcome(ctx, *, message: str):
    set_guild_cfg(ctx.guild.id, welcome_msg=message)
    await ctx.send(f"✅ Karşılama mesajı ayarlandı.\nDeğişkenler: `{{user}}`, `{{server}}`, `{{count}}`")

# ─── !setprefix ───────────────────────────────────────────────────
@bot.command(name="setprefix", aliases=["prefixayarla"])
@has_admin_perms()
async def cmd_setprefix(ctx, new_prefix: str):
    if len(new_prefix) > 5:
        return await ctx.send("❌ Prefix 5 karakterden uzun olamaz.")
    set_guild_cfg(ctx.guild.id, prefix=new_prefix)
    await ctx.send(f"✅ Prefix değiştirildi: `{new_prefix}`")

# ─── !botinfo ─────────────────────────────────────────────────────
@bot.command(name="botinfo", aliases=["botbilgi"])
async def cmd_botinfo(ctx):
    uptime = int(time.time() - bot.start_time)
    with db() as con:
        total_warns = con.execute("SELECT COUNT(*) FROM warns").fetchone()[0]
        total_bans  = con.execute("SELECT COUNT(*) FROM bans").fetchone()[0]
        total_logs  = con.execute("SELECT COUNT(*) FROM message_logs").fetchone()[0]

    em = discord.Embed(title="🤖 UltraBot Bilgisi", color=C.PURPLE,
                       timestamp=datetime.datetime.utcnow())
    if bot.user.avatar:
        em.set_thumbnail(url=bot.user.avatar.url)
    em.add_field(name="Bot Adı", value=str(bot.user))
    em.add_field(name="Bot ID", value=str(bot.user.id))
    em.add_field(name="Uptime", value=human_time(uptime))
    em.add_field(name="Sunucu Sayısı", value=str(len(bot.guilds)))
    em.add_field(name="Toplam Üye",
                 value=str(sum(g.member_count for g in bot.guilds)))
    em.add_field(name="Kayıt Edilen Mesaj", value=str(total_logs))
    em.add_field(name="Verilen Uyarı", value=str(total_warns))
    em.add_field(name="Uygulanan Ban", value=str(total_bans))
    em.add_field(name="Komut Sayısı", value=str(len(bot.commands)))
    em.set_footer(text="UltraBot v1.0 — Ultra Profesyonel Discord Botu")
    await ctx.send(embed=em)

# ─── !help ────────────────────────────────────────────────────────
@bot.command(name="help", aliases=["yardım"])
async def cmd_help(ctx):
    em = discord.Embed(title="📚 UltraBot Komut Listesi", color=C.PURPLE,
                       timestamp=datetime.datetime.utcnow())
    em.set_thumbnail(url=bot.user.display_avatar.url)

    em.add_field(name="⚠️ Uyarı Sistemi", inline=False, value=(
        "`!warn <üye> [neden]` — Uyarı ver\n"
        "`!warns <üye>` — Uyarıları listele\n"
        "`!delwarn <id>` — Uyarı sil\n"
        "`!clearwarns <üye>` — Tüm uyarıları temizle"
    ))
    em.add_field(name="🔨 Ban Sistemi", inline=False, value=(
        "`!ban <üye> [neden]` — Kalıcı ban\n"
        "`!tempban <üye> <süre> [neden]` — Geçici ban\n"
        "`!unban <id> [neden]` — Ban kaldır"
    ))
    em.add_field(name="🔇 Mute Sistemi", inline=False, value=(
        "`!mute <üye> [neden]` — Sustur\n"
        "`!tempmute <üye> <süre> [neden]` — Geçici sustur\n"
        "`!unmute <üye>` — Susturmayı kaldır\n"
        "`!timeout <üye> <süre> [neden]` — Discord timeout"
    ))
    em.add_field(name="🧹 Temizlik", inline=False, value=(
        "`!purge [miktar] [@üye]` — Mesajları temizle\n"
        "`!slowmode [saniye]` — Yavaş mod\n"
        "`!lock [kanal]` — Kanalı kilitle\n"
        "`!unlock [kanal]` — Kilidi aç"
    ))
    em.add_field(name="📋 Log & Bilgi", inline=False, value=(
        "`!userinfo [@üye]` — Üye bilgisi\n"
        "`!serverinfo` — Sunucu bilgisi\n"
        "`!modlogs <üye>` — Mod geçmişi\n"
        "`!botinfo` — Bot bilgisi\n"
        "`!note <üye> <not>` — Not ekle\n"
        "`!notes <üye>` — Notları gör"
    ))
    em.add_field(name="⚙️ Ayarlar (Admin)", inline=False, value=(
        "`!setup <log> <mod> <seslog>` — Bot kur\n"
        "`!setjoin <kanal>` — Katılma kanalı\n"
        "`!setleave <kanal>` — Ayrılma kanalı\n"
        "`!setwelcome <mesaj>` — Karşılama mesajı\n"
        "`!setprefix <prefix>` — Prefix değiştir"
    ))
    em.add_field(name="⏱️ Süre Formatı", value="`30s`, `10m`, `2h`, `1d`, `1w`", inline=False)
    em.set_footer(text="UltraBot v1.0 | !help için yardım")
    await ctx.send(embed=em)

# ─── !kick ses ────────────────────────────────────────────────────
@bot.command(name="voicekick", aliases=["seskat"])
@has_mod_perms()
async def cmd_voicekick(ctx, member: discord.Member, *, reason: str = "Belirtilmedi"):
    if not member.voice:
        return await ctx.send("❌ Bu üye şu anda bir ses kanalında değil.")
    await member.move_to(None, reason=f"[{ctx.author}] {reason}")
    em = mod_embed("🎤 Ses Kanalından Atıldı", C.ORANGE,
                   Kullanıcı=f"{member} (`{member.id}`)",
                   Moderatör=str(ctx.author),
                   Neden=reason)
    await ctx.send(embed=em)
    await bot._log(ctx.guild, "mod_channel", em)

# ─── Ses kanalı mute/unmute ───────────────────────────────────────
@bot.command(name="vmute", aliases=["sessustur"])
@has_mod_perms()
async def cmd_vmute(ctx, member: discord.Member, *, reason: str = "Belirtilmedi"):
    if not member.voice:
        return await ctx.send("❌ Bu üye ses kanalında değil.")
    await member.edit(mute=True, reason=f"[{ctx.author}] {reason}")
    em = mod_embed("🔇 Ses Susturuldu", C.ORANGE,
                   Kullanıcı=f"{member} (`{member.id}`)",
                   Moderatör=str(ctx.author),
                   Neden=reason)
    await ctx.send(embed=em)
    await bot._log(ctx.guild, "mod_channel", em)

@bot.command(name="vunmute", aliases=["sessusturmakaldır"])
@has_mod_perms()
async def cmd_vunmute(ctx, member: discord.Member):
    if not member.voice:
        return await ctx.send("❌ Bu üye ses kanalında değil.")
    await member.edit(mute=False)
    em = mod_embed("🔊 Ses Susturması Kaldırıldı", C.GREEN,
                   Kullanıcı=f"{member} (`{member.id}`)",
                   Moderatör=str(ctx.author))
    await ctx.send(embed=em)

# ─── Ses kanalı temizle (herkesi at) ─────────────────────────────
@bot.command(name="clearvoice", aliases=["sessipat"])
@has_mod_perms()
async def cmd_clearvoice(ctx, channel: discord.VoiceChannel = None):
    if not channel:
        if ctx.author.voice:
            channel = ctx.author.voice.channel
        else:
            return await ctx.send("❌ Bir ses kanalı belirt ya da ses kanalında ol.")
    count = len(channel.members)
    for member in channel.members:
        try:
            await member.move_to(None)
        except Exception:
            pass
    em = discord.Embed(title="🎤 Ses Kanalı Temizlendi",
                       description=f"**{channel.name}** kanalından {count} üye atıldı.",
                       color=C.RED)
    em.add_field(name="Moderatör", value=str(ctx.author))
    await ctx.send(embed=em)
    await bot._log(ctx.guild, "mod_channel", em)

# ─── Ping ─────────────────────────────────────────────────────────
@bot.command(name="ping")
async def cmd_ping(ctx):
    latency = round(bot.latency * 1000)
    color = C.GREEN if latency < 100 else (C.YELLOW if latency < 200 else C.RED)
    em = discord.Embed(title="🏓 Pong!", color=color)
    em.add_field(name="Gecikme", value=f"`{latency}ms`")
    await ctx.send(embed=em)

# ─── Sahip komutları ──────────────────────────────────────────────
@bot.command(name="reload")
@commands.is_owner()
async def cmd_reload(ctx):
    await ctx.send("🔄 Bot yeniden başlatılıyor...")
    await bot.close()

@bot.command(name="announce", aliases=["duyur"])
@has_admin_perms()
async def cmd_announce(ctx, channel: discord.TextChannel, *, message: str):
    em = discord.Embed(description=message, color=C.BLUE,
                       timestamp=datetime.datetime.utcnow())
    em.set_author(name=ctx.guild.name, icon_url=ctx.guild.icon.url if ctx.guild.icon else None)
    em.set_footer(text=f"Duyuran: {ctx.author}")
    await channel.send(embed=em)
    await ctx.message.add_reaction("✅")

# ═══════════════════════════════════════════════════════════════════
#          SES KANALI KÜFÜR TESPİTİ (Whisper / SpeechRecognition)
# ═══════════════════════════════════════════════════════════════════
#
# Not: Discord.py ile canlı ses dinlemek için discord.sinks kullanılır.
# Bu özellik discord.py 2.x'te mevcuttur.
# pip install discord.py[voice]
# Whisper için: pip install openai-whisper
#
# Aşağıdaki kod ses kanalındaki kullanıcıları dinleyip
# küfür tespit ederlerse işlem yapar.
# ─────────────────────────────────────────────────────────────────

VOICE_RECORD_SECONDS = 5  # Kaç saniyede bir analiz et

class ProfanitySink(discord.sinks.WaveSink):
    """Ses verisini yakalar ve küfür tespiti yapar."""
    pass

async def analyze_voice_audio(guild: discord.Guild,
                               member: discord.Member,
                               audio_data: bytes):
    """Ses verisini metne çevirip küfür tespiti yapar."""
    try:
        # Whisper ile çeviri (en doğru yöntem)
        import whisper
        import tempfile
        import os

        model = analyze_voice_audio._whisper_model
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            f.write(audio_data)
            fname = f.name

        result = await asyncio.get_event_loop().run_in_executor(
            None, lambda: model.transcribe(fname, language="tr")
        )
        os.unlink(fname)
        text = result.get("text", "")

    except ImportError:
        # Whisper yoksa SpeechRecognition dene
        try:
            import speech_recognition as sr
            import tempfile, os
            recognizer = sr.Recognizer()
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                f.write(audio_data)
                fname = f.name
            with sr.AudioFile(fname) as source:
                audio = recognizer.record(source)
            os.unlink(fname)
            text = recognizer.recognize_google(audio, language=VOICE_LANGUAGE)
        except Exception:
            return  # Ses tanıma başarısız
    except Exception as e:
        log.warning(f"Ses analiz hatası: {e}")
        return

    if not text:
        return

    log.info(f"[SES TESPİT] {member}: {text}")

    found = contains_profanity(text)
    if found:
        # Ses kanalı küfür tespiti loglama
        em = discord.Embed(
            title="🎤 Ses Kanalı Küfür Tespiti",
            description=f"{member.mention} ses kanalında küfür kullandı.",
            color=C.RED,
            timestamp=datetime.datetime.utcnow()
        )
        em.add_field(name="Kullanıcı", value=f"{member} (`{member.id}`)")
        em.add_field(name="Tespit Edilen Kelime", value=f"`{found}`")
        em.add_field(name="Ses Metni", value=text[:500])
        await bot._log(guild, "voice_log_channel", em)
        await bot._log(guild, "mod_channel", em)

        # Uyarı ver
        await _do_warn(guild, member, bot.user,
                       f"Ses kanalı küfür: `{found}`")

        with db() as con:
            warn_count = con.execute(
                "SELECT COUNT(*) FROM warns WHERE guild_id=? AND user_id=?",
                (guild.id, member.id)
            ).fetchone()[0]

        # 3+ uyarıda ses sustur
        if warn_count >= 3 and member.voice:
            await member.edit(mute=True, reason="Ses kanalı küfür tekrarı")
            em2 = discord.Embed(
                title="🔇 Ses Kanalı Susturma",
                description=f"{member.mention} ses kanalında susturuldu ({warn_count}. uyarı).",
                color=C.RED
            )
            await bot._log(guild, "mod_channel", em2)

        with db() as con:
            con.execute(
                "INSERT INTO automod_logs (guild_id,user_id,trigger,action,content,timestamp) "
                "VALUES (?,?,?,?,?,?)",
                (guild.id, member.id, f"ses_küfür:{found}", "Uyarı+SusSes",
                 text[:500], now_iso())
            )
            con.commit()

# Whisper modelini bir kez yükle (başlangıçta)
try:
    import whisper
    analyze_voice_audio._whisper_model = whisper.load_model("base")
    log.info("Whisper modeli yüklendi (base).")
except ImportError:
    analyze_voice_audio._whisper_model = None
    log.info("Whisper bulunamadı; SpeechRecognition fallback kullanılacak.")

# Ses kanalı bağlama komutu
@bot.command(name="vstart", aliases=["sesdinle"])
@has_admin_perms()
async def cmd_vstart(ctx):
    """Bot'un ses kanalını dinlemesini başlat."""
    if not VOICE_MODERATION_ENABLED:
        return await ctx.send("❌ Ses moderasyonu bu sunucuda kapalı.")
    if not ctx.author.voice:
        return await ctx.send("❌ Önce bir ses kanalına gir.")
    channel = ctx.author.voice.channel
    if ctx.guild.voice_client:
        await ctx.guild.voice_client.disconnect()

    vc = await channel.connect()

    async def finished_callback(sink, error=None):
        for user_id, audio in sink.audio_data.items():
            member = ctx.guild.get_member(user_id)
            if member and not member.bot:
                data = audio.file.read()
                if data:
                    asyncio.create_task(
                        analyze_voice_audio(ctx.guild, member, data)
                    )

    vc.start_recording(
        ProfanitySink(),
        finished_callback,
        ctx.channel
    )

    em = discord.Embed(
        title="🎤 Ses Dinleme Başladı",
        description=f"**{channel.name}** kanalı izleniyor.",
        color=C.GREEN
    )
    em.add_field(name="Küfür tespiti", value="Aktif ✅")
    em.add_field(name="Dil", value=VOICE_LANGUAGE)
    await ctx.send(embed=em)
    await bot._log(ctx.guild, "voice_log_channel", em)

@bot.command(name="vstop", aliases=["sesdurdur"])
@has_admin_perms()
async def cmd_vstop(ctx):
    """Ses dinlemeyi durdur."""
    if not ctx.guild.voice_client:
        return await ctx.send("❌ Bot şu anda bir ses kanalında değil.")
    ctx.guild.voice_client.stop_recording()
    await ctx.guild.voice_client.disconnect()
    em = discord.Embed(title="🔇 Ses Dinleme Durduruldu", color=C.GRAY)
    await ctx.send(embed=em)

# ═══════════════════════════════════════════════════════════════════
#                    SLASH KOMUTLARI (/) 
# ═══════════════════════════════════════════════════════════════════

@bot.tree.command(name="ban", description="Üye banla")
@app_commands.describe(member="Banlanacak üye", reason="Ban nedeni")
@app_commands.default_permissions(ban_members=True)
async def slash_ban(interaction: discord.Interaction,
                    member: discord.Member,
                    reason: str = "Belirtilmedi"):
    await interaction.response.defer()
    await _do_ban(interaction.guild, member, interaction.user, reason)
    em = mod_embed("🔨 Üye Banlandı", C.RED,
                   Kullanıcı=f"{member} (`{member.id}`)",
                   Moderatör=str(interaction.user),
                   Neden=reason)
    await interaction.followup.send(embed=em)
    await bot._log(interaction.guild, "mod_channel", em)

@bot.tree.command(name="warn", description="Üyeyi uyar")
@app_commands.describe(member="Uyarılacak üye", reason="Uyarı nedeni")
@app_commands.default_permissions(manage_messages=True)
async def slash_warn(interaction: discord.Interaction,
                     member: discord.Member,
                     reason: str = "Belirtilmedi"):
    await interaction.response.defer()
    await _do_warn(interaction.guild, member, interaction.user, reason)
    with db() as con:
        count = con.execute(
            "SELECT COUNT(*) FROM warns WHERE guild_id=? AND user_id=?",
            (interaction.guild.id, member.id)
        ).fetchone()[0]
    em = mod_embed("⚠️ Uyarı Verildi", C.ORANGE,
                   Kullanıcı=f"{member}",
                   Moderatör=str(interaction.user),
                   Neden=reason,
                   Toplam_Uyarı=str(count))
    await interaction.followup.send(embed=em)
    await bot._log(interaction.guild, "mod_channel", em)

@bot.tree.command(name="userinfo", description="Üye bilgisi göster")
@app_commands.describe(member="Bilgi alınacak üye")
async def slash_userinfo(interaction: discord.Interaction,
                         member: discord.Member = None):
    await interaction.response.defer()
    member = member or interaction.user
    em = discord.Embed(title=f"👤 {member}", color=member.color)
    em.set_thumbnail(url=member.display_avatar.url)
    em.add_field(name="ID", value=str(member.id))
    em.add_field(name="Katılma",
                 value=f"<t:{int(member.joined_at.timestamp())}:R>" if member.joined_at else "?")
    em.add_field(name="Hesap Oluşturma",
                 value=f"<t:{int(member.created_at.timestamp())}:R>")
    em.add_field(name="En Yüksek Rol", value=member.top_role.mention)
    await interaction.followup.send(embed=em)

@bot.tree.command(name="purge", description="Mesajları temizle")
@app_commands.describe(amount="Silinecek mesaj sayısı (1-100)")
@app_commands.default_permissions(manage_messages=True)
async def slash_purge(interaction: discord.Interaction, amount: int = 10):
    await interaction.response.defer(ephemeral=True)
    deleted = await interaction.channel.purge(limit=min(amount, 100))
    await interaction.followup.send(f"✅ {len(deleted)} mesaj silindi.", ephemeral=True)

@bot.tree.command(name="ping", description="Bot gecikmesini göster")
async def slash_ping(interaction: discord.Interaction):
    latency = round(bot.latency * 1000)
    color = C.GREEN if latency < 100 else (C.YELLOW if latency < 200 else C.RED)
    em = discord.Embed(title="🏓 Pong!", color=color)
    em.add_field(name="Gecikme", value=f"`{latency}ms`")
    await interaction.response.send_message(embed=em)

# ═══════════════════════════════════════════════════════════════════
#                       BAŞLAT
# ═══════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    if BOT_TOKEN == "BURAYA_TOKEN_YAZ":
        print("❌ HATA: BOT_TOKEN değişkenini doldurman gerekiyor!")
        print("   Bot tokenını Discord Developer Portal'dan al:")
        print("   https://discord.com/developers/applications")
        exit(1)
    log.info("UltraBot başlatılıyor...")
    bot.run(BOT_TOKEN, log_handler=None)
