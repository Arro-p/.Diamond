import asyncio
import datetime
import os
import random
import re
import sqlite3
import time
from typing import Optional

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

load_dotenv()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
GUILD_ID = os.getenv("GUILD_ID")

# ==========================================
# AI CONFIGURATION
# ==========================================

MAX_TICKET_AI_REPLIES = 4  # Max AI replies per ticket (separate from @mention AI)
DAILY_AI_LIMIT = 3         # Regular members: max @bot AI messages per day
BOOSTER_DAILY_AI_LIMIT = 5 # Server boosters: max @bot AI messages per day
STAFF_DAILY_AI_LIMIT = 5   # Support team / staff: max @bot AI messages per day
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_MODEL = "openrouter/free"

# ==========================================
# DATABASE SETUP
# ==========================================

db = sqlite3.connect("diamondbot.sqlite")
db.row_factory = sqlite3.Row
cursor = db.cursor()

cursor.executescript("""
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    xp INTEGER DEFAULT 0,
    level INTEGER DEFAULT 0,
    messages INTEGER DEFAULT 0,
    PRIMARY KEY (user_id, guild_id)
);

CREATE TABLE IF NOT EXISTS settings (
    guild_id TEXT PRIMARY KEY,
    verify_role TEXT,
    ticket_category TEXT,
    support_role TEXT,
    level_channel TEXT,
    welcome_channel TEXT,
    welcome_message TEXT
);

CREATE TABLE IF NOT EXISTS tickets (
    channel_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    ai_replies INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS ai_usage (
    user_id TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    usage_date TEXT NOT NULL,
    count INTEGER DEFAULT 0,
    PRIMARY KEY (user_id, guild_id, usage_date)
);

CREATE TABLE IF NOT EXISTS giveaways (
    message_id TEXT PRIMARY KEY,
    channel_id TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    prize TEXT NOT NULL,
    winners_count INTEGER NOT NULL,
    end_time REAL NOT NULL,
    host_id TEXT NOT NULL,
    ended INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS giveaway_entries (
    message_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    PRIMARY KEY (message_id, user_id)
);
""")

# Safe migrations for existing databases
for alter_sql in [
    "ALTER TABLE tickets ADD COLUMN ai_replies INTEGER DEFAULT 0",
    "ALTER TABLE settings ADD COLUMN level_channel TEXT",
    "ALTER TABLE settings ADD COLUMN welcome_channel TEXT",
    "ALTER TABLE settings ADD COLUMN welcome_message TEXT",
]:
    try:
        cursor.execute(alter_sql)
    except sqlite3.OperationalError:
        pass

db.commit()


# ==========================================
# DATABASE & PERMISSION HELPERS
# ==========================================

def get_user(user_id: int, guild_id: int) -> sqlite3.Row:
    cursor.execute(
        "INSERT OR IGNORE INTO users (user_id, guild_id) VALUES (?, ?)",
        (str(user_id), str(guild_id)),
    )
    db.commit()
    cursor.execute(
        "SELECT * FROM users WHERE user_id = ? AND guild_id = ?",
        (str(user_id), str(guild_id)),
    )
    return cursor.fetchone()


def update_user(xp: int, level: int, user_id: int, guild_id: int) -> None:
    cursor.execute(
        """
        UPDATE users
        SET xp = ?, level = ?, messages = messages + 1
        WHERE user_id = ? AND guild_id = ?
        """,
        (xp, level, str(user_id), str(guild_id)),
    )
    db.commit()


def get_settings(guild_id: int) -> Optional[sqlite3.Row]:
    cursor.execute("SELECT * FROM settings WHERE guild_id = ?", (str(guild_id),))
    return cursor.fetchone()


def save_settings(
    guild_id: int,
    verify_role: Optional[int] = None,
    ticket_category: Optional[int] = None,
    support_role: Optional[int] = None,
    level_channel: Optional[int] = None,
    welcome_channel: Optional[int] = None,
    welcome_message: Optional[str] = None,
) -> None:
    cursor.execute(
        """
        INSERT INTO settings (
            guild_id, verify_role, ticket_category, support_role,
            level_channel, welcome_channel, welcome_message
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(guild_id) DO UPDATE SET
            verify_role = COALESCE(excluded.verify_role, settings.verify_role),
            ticket_category = COALESCE(excluded.ticket_category, settings.ticket_category),
            support_role = COALESCE(excluded.support_role, settings.support_role),
            level_channel = COALESCE(excluded.level_channel, settings.level_channel),
            welcome_channel = COALESCE(excluded.welcome_channel, settings.welcome_channel),
            welcome_message = COALESCE(excluded.welcome_message, settings.welcome_message)
        """,
        (
            str(guild_id),
            str(verify_role) if verify_role else None,
            str(ticket_category) if ticket_category else None,
            str(support_role) if support_role else None,
            str(level_channel) if level_channel else None,
            str(welcome_channel) if welcome_channel else None,
            welcome_message,
        ),
    )
    db.commit()


def get_daily_ai_count(user_id: int, scope_id: int) -> int:
    today = datetime.date.today().isoformat()
    cursor.execute(
        "SELECT count FROM ai_usage WHERE user_id = ? AND guild_id = ? AND usage_date = ?",
        (str(user_id), str(scope_id), today),
    )
    row = cursor.fetchone()
    return int(row["count"]) if row else 0


def increment_daily_ai_count(user_id: int, scope_id: int) -> int:
    today = datetime.date.today().isoformat()
    cursor.execute(
        """
        INSERT INTO ai_usage (user_id, guild_id, usage_date, count)
        VALUES (?, ?, ?, 1)
        ON CONFLICT(user_id, guild_id, usage_date) DO UPDATE SET
            count = count + 1
        """,
        (str(user_id), str(scope_id), today),
    )
    db.commit()
    return get_daily_ai_count(user_id, scope_id)


def get_user_daily_ai_limit(member: discord.Member, guild_id: int) -> int:
    if is_staff(member, guild_id):
        return STAFF_DAILY_AI_LIMIT
    if member.premium_since is not None:
        return BOOSTER_DAILY_AI_LIMIT
    return DAILY_AI_LIMIT


def xp_required(level: int) -> int:
    return 100 + level * 50


def get_progress(xp: int, level: int) -> int:
    return min(100, int((xp / xp_required(level)) * 100))


def is_staff(member: discord.Member, guild_id: int) -> bool:
    if member.guild_permissions.administrator or member.guild_permissions.manage_channels:
        return True
    settings = get_settings(guild_id)
    if settings and settings["support_role"]:
        return any(role.id == int(settings["support_role"]) for role in member.roles)
    return False


def parse_duration(duration_str: str) -> Optional[int]:
    """Parse duration like 30s, 10m, 2h, 1d into seconds."""
    match = re.fullmatch(r"(\d+)\s*([smhd])", duration_str.strip().lower())
    if not match:
        return None
    amount = int(match.group(1))
    unit = match.group(2)
    multipliers = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    return amount * multipliers[unit]


# ==========================================
# OPENROUTER AI HELPERS
# ==========================================

async def call_openrouter(messages: list[dict[str, str]]) -> Optional[str]:
    if not OPENROUTER_API_KEY:
        print("ERROR: Missing OPENROUTER_API_KEY in .env")
        return None

    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": OPENROUTER_MODEL,
        "messages": messages,
    }

    try:
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                OPENROUTER_URL, headers=headers, json=payload
            ) as resp:
                if resp.status != 200:
                    print(f"OpenRouter error {resp.status}: {await resp.text()}")
                    return None
                data = await resp.json()
                return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        print(f"OpenRouter request failed: {e}")
        return None


async def ask_ticket_ai(
    history: list[dict[str, str]], reply_number: int
) -> Optional[str]:
    system_prompt = (
        "You are a helpful, friendly Discord server support assistant. "
        "Keep answers clear, concise, and under 1500 characters."
    )

    if reply_number >= MAX_TICKET_AI_REPLIES:
        system_prompt += (
            f" IMPORTANT: This is your {MAX_TICKET_AI_REPLIES}th and final automated reply in this ticket. "
            "Do your best to help with their latest message, and if the issue is still "
            "not completely solved, politely apologize to the user and tell them to please "
            "wait for a human staff member to assist them."
        )

    return await call_openrouter([{"role": "system", "content": system_prompt}] + history)


async def ask_general_ai(prompt: str) -> Optional[str]:
    messages = [
        {
            "role": "system",
            "content": "You are a helpful, friendly AI assistant on Discord. Keep answers clear and under 1800 characters.",
        },
        {"role": "user", "content": prompt},
    ]
    return await call_openrouter(messages)


# ==========================================
# PERSISTENT VIEWS (BUTTONS)
# ==========================================

class VerifyView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Verify",
        emoji="✅",
        style=discord.ButtonStyle.success,
        custom_id="diamond_verify",
    )
    async def verify_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        await interaction.response.defer(ephemeral=True)

        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await interaction.followup.send(
                "This button only works inside a server.", ephemeral=True
            )

        settings = get_settings(interaction.guild.id)
        if not settings or not settings["verify_role"]:
            return await interaction.followup.send(
                "Verification has not been configured. Ask an admin to run `/setup-verify`.",
                ephemeral=True,
            )

        role = interaction.guild.get_role(int(settings["verify_role"]))
        if not role or role.managed:
            return await interaction.followup.send(
                "The verification role is unavailable.", ephemeral=True
            )

        if role in interaction.user.roles:
            return await interaction.followup.send(
                "You are already verified!", ephemeral=True
            )

        try:
            await interaction.user.add_roles(role)
            await interaction.followup.send(
                "✅ You have successfully verified!", ephemeral=True
            )
        except discord.Forbidden:
            await interaction.followup.send(
                "I don't have permission to assign that role. Move my bot role above the verification role in Server Settings -> Roles.",
                ephemeral=True,
            )


class GiveawayView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Enter Giveaway",
        emoji="🎉",
        style=discord.ButtonStyle.primary,
        custom_id="diamond_giveaway_enter",
    )
    async def enter_giveaway(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        if not interaction.message:
            return

        msg_id = str(interaction.message.id)
        cursor.execute("SELECT * FROM giveaways WHERE message_id = ?", (msg_id,))
        gw = cursor.fetchone()

        if not gw or gw["ended"]:
            return await interaction.response.send_message(
                "This giveaway has already ended!", ephemeral=True
            )

        user_id = str(interaction.user.id)
        cursor.execute(
            "SELECT 1 FROM giveaway_entries WHERE message_id = ? AND user_id = ?",
            (msg_id, user_id),
        )
        already_entered = cursor.fetchone() is not None

        if already_entered:
            cursor.execute(
                "DELETE FROM giveaway_entries WHERE message_id = ? AND user_id = ?",
                (msg_id, user_id),
            )
            db.commit()
            reply_text = "You have left the giveaway."
        else:
            cursor.execute(
                "INSERT INTO giveaway_entries (message_id, user_id) VALUES (?, ?)",
                (msg_id, user_id),
            )
            db.commit()
            reply_text = "🎉 You have entered the giveaway! Good luck!"

        cursor.execute(
            "SELECT COUNT(*) AS total FROM giveaway_entries WHERE message_id = ?",
            (msg_id,),
        )
        total_entries = cursor.fetchone()["total"]

        if interaction.message.embeds:
            embed = interaction.message.embeds[0]
            for i, field in enumerate(embed.fields):
                if field.name == "Entries":
                    embed.set_field_at(i, name="Entries", value=str(total_entries), inline=True)
                    break
            try:
                await interaction.message.edit(embed=embed)
            except discord.HTTPException:
                pass

        await interaction.response.send_message(reply_text, ephemeral=True)


class TicketControlsView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Claim Ticket",
        emoji="🙋",
        style=discord.ButtonStyle.secondary,
        custom_id="diamond_claim_ticket",
    )
    async def claim_ticket_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message(
                "This button only works in a server.", ephemeral=True
            )

        if not is_staff(interaction.user, interaction.guild.id):
            return await interaction.response.send_message(
                "Only support staff can claim tickets.", ephemeral=True
            )

        button.disabled = True
        button.label = f"Claimed by {interaction.user.display_name}"
        await interaction.response.edit_message(view=self)
        await interaction.followup.send(
            f"✅ {interaction.user.mention} has claimed this ticket and will assist you."
        )

    @discord.ui.button(
        label="Close Ticket",
        emoji="🔒",
        style=discord.ButtonStyle.danger,
        custom_id="diamond_close_ticket",
    )
    async def close_ticket_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        await interaction.response.defer()

        if (
            not interaction.guild
            or not isinstance(interaction.user, discord.Member)
            or not isinstance(interaction.channel, discord.TextChannel)
        ):
            return

        cursor.execute(
            "SELECT * FROM tickets WHERE channel_id = ?", (str(interaction.channel.id),)
        )
        ticket = cursor.fetchone()

        if not ticket:
            return await interaction.followup.send(
                "This ticket is already closed.", ephemeral=True
            )

        if (
            str(interaction.user.id) != ticket["user_id"]
            and not is_staff(interaction.user, interaction.guild.id)
        ):
            return await interaction.followup.send(
                "Only the ticket owner or support staff can close this ticket.",
                ephemeral=True,
            )

        await interaction.followup.send(
            f"🔒 Ticket closed by {interaction.user.mention}. Deleting channel in 3 seconds..."
        )

        cursor.execute(
            "DELETE FROM tickets WHERE channel_id = ?", (str(interaction.channel.id),)
        )
        db.commit()
        bot.ticket_history.pop(interaction.channel.id, None)

        await asyncio.sleep(3)
        try:
            await interaction.channel.delete()
        except discord.HTTPException:
            pass


class TicketPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Create Ticket",
        emoji="🎫",
        style=discord.ButtonStyle.primary,
        custom_id="diamond_ticket",
    )
    async def create_ticket_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        await interaction.response.defer(ephemeral=True)

        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await interaction.followup.send(
                "This button can only be used inside a server.", ephemeral=True
            )

        try:
            settings = get_settings(interaction.guild.id)
            if not settings or not settings["ticket_category"] or not settings["support_role"]:
                return await interaction.followup.send(
                    "The ticket system is not configured. Ask an admin to run `/setup-tickets`.",
                    ephemeral=True,
                )

            cursor.execute(
                "SELECT * FROM tickets WHERE user_id = ? AND guild_id = ?",
                (str(interaction.user.id), str(interaction.guild.id)),
            )
            existing = cursor.fetchone()

            if existing:
                existing_channel = interaction.guild.get_channel(int(existing["channel_id"]))
                if isinstance(existing_channel, discord.TextChannel):
                    return await interaction.followup.send(
                        f"You already have a ticket: {existing_channel.mention}",
                        ephemeral=True,
                    )
                cursor.execute(
                    "DELETE FROM tickets WHERE channel_id = ?", (existing["channel_id"],)
                )
                db.commit()

            raw_category = interaction.guild.get_channel(int(settings["ticket_category"]))
            category = (
                raw_category if isinstance(raw_category, discord.CategoryChannel) else None
            )
            support_role = interaction.guild.get_role(int(settings["support_role"]))

            safe_name = re.sub(r"[^a-z0-9-]", "-", f"ticket-{interaction.user.name}".lower())[:80]

            overwrites: dict[
                discord.Role | discord.Member | discord.Object, discord.PermissionOverwrite
            ] = {
                interaction.guild.default_role: discord.PermissionOverwrite(view_channel=False),
                interaction.user: discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True,
                    attach_files=True,
                ),
                interaction.guild.me: discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    manage_channels=True,
                ),
            }

            if support_role:
                overwrites[support_role] = discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True,
                    attach_files=True,
                )

            channel = await interaction.guild.create_text_channel(
                name=safe_name,
                category=category,
                overwrites=overwrites,
            )

            cursor.execute(
                "INSERT INTO tickets (channel_id, user_id, guild_id, ai_replies) VALUES (?, ?, ?, 0)",
                (str(channel.id), str(interaction.user.id), str(interaction.guild.id)),
            )
            db.commit()

            embed = discord.Embed(
                title="🎫 Support Ticket",
                description=(
                    f"Welcome {interaction.user.mention}!\n\n"
                    "Please explain your issue below. A staff member will be with you shortly.\n\n"
                    "💡 **If you want instant answers without waiting, you can reply to this message and I'll reply back!**"
                ),
                color=0x3498DB,
                timestamp=discord.utils.utcnow(),
            )
            embed.add_field(name="Ticket Owner", value=interaction.user.mention, inline=True)

            await channel.send(
                content=f"{interaction.user.mention} <@&{settings['support_role']}>",
                embed=embed,
                view=TicketControlsView(),
            )

            await interaction.followup.send(
                f"Your ticket has been created: {channel.mention}", ephemeral=True
            )

        except discord.Forbidden:
            await interaction.followup.send(
                "I don't have permission to create ticket channels. Give my bot role **Administrator** or **Manage Channels**.",
                ephemeral=True,
            )
        except Exception as e:
            print(f"Create ticket error: {e}")
            await interaction.followup.send(
                f"Error creating ticket: `{e}`",
                ephemeral=True,
            )


# ==========================================
# BOT CLASS & SETUP
# ==========================================

class DiamondBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(command_prefix="!", intents=intents)
        self.cooldowns: dict[str, float] = {}
        self.ticket_history: dict[int, list[dict[str, str]]] = {}

    async def setup_hook(self):
        self.add_view(VerifyView())
        self.add_view(TicketPanelView())
        self.add_view(TicketControlsView())
        self.add_view(GiveawayView())
        self.check_giveaways.start()

        synced_global = await self.tree.sync()
        print(f"Synced {len(synced_global)} global commands: {[c.name for c in synced_global]}")

        if GUILD_ID:
            try:
                guild = discord.Object(id=int(GUILD_ID))
                self.tree.clear_commands(guild=guild)
                await self.tree.sync(guild=guild)
                print(f"Cleared old guild-only commands for {GUILD_ID}.")
            except Exception as e:
                print(f"Note: could not clear guild commands: {e}")

    async def on_ready(self):
        print(f"Diamond Bot online as {self.user} (ID: {self.user.id})")
        await self.change_presence(activity=discord.Game(name="Diamond Bot | /rank"))

    @tasks.loop(seconds=15)
    async def check_giveaways(self):
        now = time.time()
        cursor.execute(
            "SELECT * FROM giveaways WHERE ended = 0 AND end_time <= ?", (now,)
        )
        expired = cursor.fetchall()

        for gw in expired:
            cursor.execute(
                "UPDATE giveaways SET ended = 1 WHERE message_id = ?",
                (gw["message_id"],),
            )
            db.commit()

            channel = self.get_channel(int(gw["channel_id"]))
            if not isinstance(channel, discord.TextChannel):
                continue

            cursor.execute(
                "SELECT user_id FROM giveaway_entries WHERE message_id = ?",
                (gw["message_id"],),
            )
            entrants = [row["user_id"] for row in cursor.fetchall()]

            if entrants:
                count = min(int(gw["winners_count"]), len(entrants))
                winners = random.sample(entrants, count)
                winner_mentions = ", ".join(f"<@{uid}>" for uid in winners)
                result_text = f"🎉 Congratulations {winner_mentions}! You won **{gw['prize']}**!"
            else:
                winner_mentions = "No one entered."
                result_text = f"Giveaway for **{gw['prize']}** ended with no entries."

            try:
                msg = await channel.fetch_message(int(gw["message_id"]))
                embed = discord.Embed(
                    title=f"🎉 Giveaway Ended: {gw['prize']}",
                    description=f"**Winner(s):** {winner_mentions}\n**Hosted by:** <@{gw['host_id']}>",
                    color=0x95A5A6,
                    timestamp=discord.utils.utcnow(),
                )
                embed.add_field(name="Entries", value=str(len(entrants)), inline=True)
                await msg.edit(embed=embed, view=None)
            except discord.HTTPException:
                pass

            try:
                await channel.send(result_text)
            except discord.HTTPException:
                pass

    @check_giveaways.before_loop
    async def before_check_giveaways(self):
        await self.wait_until_ready()


bot = DiamondBot()


# ==========================================
# WELCOME EVENT
# ==========================================

@bot.event
async def on_member_join(member: discord.Member):
    settings = get_settings(member.guild.id)
    if not settings or not settings["welcome_channel"]:
        return

    channel = member.guild.get_channel(int(settings["welcome_channel"]))
    if not isinstance(channel, discord.TextChannel):
        return

    raw_msg = settings["welcome_message"] or (
        "Welcome {user} to **{server}**! We're glad to have you here."
    )
    formatted_msg = raw_msg.replace("{user}", member.mention).replace(
        "{server}", member.guild.name
    )

    embed = discord.Embed(
        title=f"👋 Welcome to {member.guild.name}!",
        description=formatted_msg,
        color=0x2ECC71,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.set_footer(text=f"Member #{member.guild.member_count}")

    try:
        await channel.send(content=member.mention, embed=embed)
    except discord.HTTPException:
        pass


# ==========================================
# MESSAGE HANDLER (TICKET AI + @BOT AI + XP)
# ==========================================

@bot.event
async def on_message(message: discord.Message):
    if not message.guild or message.author.bot:
        return

    # 1. Ticket AI (replying to the bot inside an active ticket)
    if message.reference and message.reference.message_id:
        cursor.execute(
            "SELECT * FROM tickets WHERE channel_id = ?", (str(message.channel.id),)
        )
        ticket = cursor.fetchone()

        if ticket:
            try:
                replied_msg = message.reference.resolved
                if not isinstance(replied_msg, discord.Message):
                    replied_msg = await message.channel.fetch_message(
                        message.reference.message_id
                    )
            except discord.HTTPException:
                replied_msg = None

            if bot.user and replied_msg and replied_msg.author.id == bot.user.id:
                ai_replies = ticket["ai_replies"]

                if ai_replies < MAX_TICKET_AI_REPLIES:
                    next_reply_num = ai_replies + 1
                    history = bot.ticket_history.setdefault(message.channel.id, [])
                    history.append({"role": "user", "content": message.content})

                    async with message.channel.typing():
                        ai_response = await ask_ticket_ai(history, next_reply_num)

                    if ai_response:
                        history.append({"role": "assistant", "content": ai_response})
                        cursor.execute(
                            "UPDATE tickets SET ai_replies = ? WHERE channel_id = ?",
                            (next_reply_num, str(message.channel.id)),
                        )
                        db.commit()
                        await message.reply(ai_response[:2000], mention_author=False)
                    else:
                        await message.reply(
                            "Sorry, I couldn't connect to the AI right now. Please wait for a staff member!",
                            mention_author=False,
                        )
                return

    # 2. General @bot AI in any channel (separate from ticket AI)
    if bot.user and not message.mention_everyone and isinstance(message.author, discord.Member):
        raw_user_ping = bool(re.search(rf"<@!?{bot.user.id}>", message.content))
        bot_role_ping = any(
            role in message.role_mentions
            for role in message.guild.me.roles
            if role.is_bot_managed()
        )
        is_mentioned = (
            bot.user.mentioned_in(message)
            or raw_user_ping
            or bot_role_ping
        )

        if is_mentioned:
            print(f"[AI PING] From {message.author} in #{message.channel}: {message.content!r}")

            prompt = re.sub(rf"<@!?{bot.user.id}>", "", message.content)
            for role in message.guild.me.roles:
                if role.is_bot_managed():
                    prompt = re.sub(rf"<@&{role.id}>", "", prompt)
            prompt = prompt.strip()

            if not prompt:
                try:
                    await message.reply(
                        "Please include a question after mentioning me!",
                        mention_author=False,
                    )
                except discord.HTTPException:
                    await message.channel.send(
                        f"{message.author.mention} Please include a question after mentioning me!"
                    )
                return

            daily_limit = get_user_daily_ai_limit(message.author, message.guild.id)
            used_today = get_daily_ai_count(message.author.id, message.guild.id)

            if used_today >= daily_limit:
                limit_msg = (
                    f"You've used all **{daily_limit}/{daily_limit}** of your daily AI messages. "
                    "Try again tomorrow!"
                )
                try:
                    await message.reply(limit_msg, mention_author=False)
                except discord.HTTPException:
                    await message.channel.send(f"{message.author.mention} {limit_msg}")
                return

            try:
                async with message.channel.typing():
                    reply = await ask_general_ai(prompt)
            except discord.HTTPException:
                reply = await ask_general_ai(prompt)

            if not reply:
                err_msg = (
                    "Sorry, I couldn't get a response from the AI right now. "
                    "Your daily limit was not used."
                )
                try:
                    await message.reply(err_msg, mention_author=False)
                except discord.HTTPException:
                    await message.channel.send(f"{message.author.mention} {err_msg}")
                return

            new_count = increment_daily_ai_count(message.author.id, message.guild.id)
            remaining = daily_limit - new_count

            embed = discord.Embed(
                description=reply[:4000],
                color=0x9B59B6,
            )
            embed.set_footer(text=f"Daily AI uses left: {remaining}/{daily_limit}")

            try:
                await message.reply(embed=embed, mention_author=False)
            except discord.HTTPException as e:
                print(f"[AI PING] Reply with embed failed ({e}), sending plain text.")
                await message.channel.send(
                    f"{message.author.mention} {reply[:1800]}\n*(Daily AI uses left: {remaining}/{daily_limit})*"
                )
            return

    # 3. XP & Leveling System
    key = f"{message.guild.id}-{message.author.id}"
    now = time.time()

    if key in bot.cooldowns and now - bot.cooldowns[key] < 60:
        return

    bot.cooldowns[key] = now

    user = get_user(message.author.id, message.guild.id)
    earned_xp = random.randint(15, 25)

    xp = user["xp"] + earned_xp
    level = user["level"]

    if xp >= xp_required(level):
        xp -= xp_required(level)
        level += 1

        settings = get_settings(message.guild.id)
        if settings and settings["level_channel"]:
            level_ch = message.guild.get_channel(int(settings["level_channel"]))
            if isinstance(level_ch, discord.TextChannel):
                embed = discord.Embed(
                    title="LEVEL UP!",
                    description=f"Congratulations {message.author.mention}!\nYou reached **Level {level}**!",
                    color=0x3498DB,
                    timestamp=discord.utils.utcnow(),
                )
                embed.set_thumbnail(url=message.author.display_avatar.url)

                try:
                    await level_ch.send(content=message.author.mention, embed=embed)
                except discord.HTTPException:
                    pass

    update_user(xp, level, message.author.id, message.guild.id)


# ==========================================
# SLASH COMMANDS
# ==========================================

@bot.tree.command(name="setup-levels", description="Set the channel where level-up messages are sent.")
@app_commands.describe(channel="Channel for level-up announcements")
@app_commands.default_permissions(administrator=True)
async def setup_levels(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        return

    save_settings(interaction.guild.id, level_channel=channel.id)
    await interaction.response.send_message(
        f"Level-up announcements will now be sent to {channel.mention}.", ephemeral=True
    )


@bot.tree.command(name="setup-welcome", description="Configure the welcome channel and message.")
@app_commands.describe(
    channel="Channel where welcome messages will be sent",
    message="Optional custom message (use {user} and {server})",
)
@app_commands.default_permissions(administrator=True)
async def setup_welcome(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
    message: Optional[str] = None,
):
    if not interaction.guild:
        return

    save_settings(
        interaction.guild.id,
        welcome_channel=channel.id,
        welcome_message=message,
    )
    await interaction.response.send_message(
        f"Welcome channel set to {channel.mention}.", ephemeral=True
    )


@bot.tree.command(name="giveaway", description="Start a new giveaway.")
@app_commands.describe(
    prize="What are you giving away?",
    duration="How long it lasts (e.g., 30s, 10m, 2h, 1d)",
    winners="Number of winners (default: 1)",
    channel="Channel to post the giveaway (optional)",
)
@app_commands.default_permissions(manage_guild=True)
async def giveaway(
    interaction: discord.Interaction,
    prize: str,
    duration: str,
    winners: int = 1,
    channel: Optional[discord.TextChannel] = None,
):
    if not interaction.guild:
        return

    seconds = parse_duration(duration)
    if not seconds or seconds < 10:
        return await interaction.response.send_message(
            "Invalid duration. Use formats like `30s`, `10m`, `2h`, or `1d` (minimum 10s).",
            ephemeral=True,
        )

    if winners < 1 or winners > 20:
        return await interaction.response.send_message(
            "Winners must be between 1 and 20.", ephemeral=True
        )

    target_channel = channel or interaction.channel
    if not isinstance(target_channel, discord.TextChannel):
        return await interaction.response.send_message(
            "Please pick a valid text channel.", ephemeral=True
        )

    end_time = time.time() + seconds
    end_ts = int(end_time)

    embed = discord.Embed(
        title=f"🎉 {prize}",
        description=(
            f"Click the button below to enter!\n\n"
            f"**Ends:** <t:{end_ts}:R> (<t:{end_ts}:F>)\n"
            f"**Hosted by:** {interaction.user.mention}"
        ),
        color=0xE91E63,
        timestamp=datetime.datetime.fromtimestamp(end_time, tz=datetime.timezone.utc),
    )
    embed.add_field(name="Winners", value=str(winners), inline=True)
    embed.add_field(name="Entries", value="0", inline=True)
    embed.set_footer(text="Ends at")

    msg = await target_channel.send(embed=embed, view=GiveawayView())

    cursor.execute(
        """
        INSERT INTO giveaways (message_id, channel_id, guild_id, prize, winners_count, end_time, host_id, ended)
        VALUES (?, ?, ?, ?, ?, ?, ?, 0)
        """,
        (
            str(msg.id),
            str(target_channel.id),
            str(interaction.guild.id),
            prize,
            winners,
            end_time,
            str(interaction.user.id),
        ),
    )
    db.commit()

    await interaction.response.send_message(
        f"🎉 Giveaway started in {target_channel.mention}!", ephemeral=True
    )


@bot.tree.command(name="giveaway-reroll", description="Pick a new winner for an ended giveaway.")
@app_commands.describe(message_id="The message ID of the giveaway")
@app_commands.default_permissions(manage_guild=True)
async def giveaway_reroll(interaction: discord.Interaction, message_id: str):
    if not interaction.guild:
        return

    cursor.execute(
        "SELECT * FROM giveaways WHERE message_id = ? AND guild_id = ?",
        (message_id.strip(), str(interaction.guild.id)),
    )
    gw = cursor.fetchone()

    if not gw:
        return await interaction.response.send_message(
            "Giveaway not found.", ephemeral=True
        )

    cursor.execute(
        "SELECT user_id FROM giveaway_entries WHERE message_id = ?",
        (gw["message_id"],),
    )
    entrants = [row["user_id"] for row in cursor.fetchall()]

    if not entrants:
        return await interaction.response.send_message(
            "No one entered that giveaway.", ephemeral=True
        )

    winner = random.choice(entrants)
    await interaction.response.send_message(
        f"🎉 New winner for **{gw['prize']}**: <@{winner}>! Congratulations!"
    )


@bot.tree.command(name="rank", description="View your or another member's rank.")
@app_commands.describe(user="Member to check")
async def rank(interaction: discord.Interaction, user: Optional[discord.Member] = None):
    if not interaction.guild:
        return await interaction.response.send_message(
            "This command can only be used in a server.", ephemeral=True
        )

    target = user or interaction.user
    data = get_user(target.id, interaction.guild.id)

    progress = get_progress(data["xp"], data["level"])
    filled = progress // 10
    progress_bar = "█" * filled + "░" * (10 - filled)

    embed = discord.Embed(title=f"{target.name}'s Rank", color=0x3498DB)
    embed.set_thumbnail(url=target.display_avatar.url)
    embed.add_field(name="Level", value=str(data["level"]), inline=True)
    embed.add_field(name="XP", value=f"{data['xp']}/{xp_required(data['level'])}", inline=True)
    embed.add_field(name="Messages", value=str(data["messages"]), inline=True)
    embed.add_field(name="Progress", value=f"`{progress_bar}` {progress}%", inline=False)
    embed.set_footer(text="Diamond Bot Leveling System")

    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="leaderboard", description="View the server XP leaderboard.")
async def leaderboard(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message(
            "This command can only be used in a server.", ephemeral=True
        )

    cursor.execute(
        """
        SELECT * FROM users
        WHERE guild_id = ?
        ORDER BY level DESC, xp DESC
        LIMIT 10
        """,
        (str(interaction.guild.id),),
    )
    users = cursor.fetchall()

    if users:
        lines = "\n".join(
            f"**{i + 1}.** <@{u['user_id']}> — Level **{u['level']}** ({u['xp']} XP)"
            for i, u in enumerate(users)
        )
    else:
        lines = "No users have earned XP yet."

    embed = discord.Embed(
        title="🏆 Server Leaderboard",
        description=lines,
        color=0xF1C40F,
    )
    embed.set_footer(text="Diamond Bot")

    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="setup-verify", description="Configure the verification system.")
@app_commands.describe(role="Role given after verification")
@app_commands.default_permissions(administrator=True)
async def setup_verify(interaction: discord.Interaction, role: discord.Role):
    if not interaction.guild:
        return

    save_settings(interaction.guild.id, verify_role=role.id)
    await interaction.response.send_message(
        f"Verification role configured: {role.mention}", ephemeral=True
    )


@bot.tree.command(name="verify-panel", description="Create the verification panel.")
@app_commands.default_permissions(administrator=True)
async def verify_panel(interaction: discord.Interaction):
    embed = discord.Embed(
        title="Server Verification",
        description=(
            "Welcome to our server!\n\n"
            "Click the button below to verify and receive access to the server.\n\n"
            "Please follow our server rules."
        ),
        color=0x2ECC71,
    )
    embed.set_footer(text="Diamond Bot Verification")

    await interaction.response.send_message(embed=embed, view=VerifyView())


@bot.tree.command(name="setup-tickets", description="Configure the ticket system.")
@app_commands.describe(
    support="Support team role",
    category="Ticket category (optional - auto-creates one if left blank)",
)
@app_commands.default_permissions(administrator=True)
async def setup_tickets(
    interaction: discord.Interaction,
    support: discord.Role,
    category: Optional[discord.CategoryChannel] = None,
):
    await interaction.response.defer(ephemeral=True)

    if not interaction.guild:
        return await interaction.followup.send(
            "This command can only be used in a server.", ephemeral=True
        )

    if category is None:
        category = discord.utils.get(interaction.guild.categories, name="Tickets")
        if category is None:
            category = await interaction.guild.create_category("Tickets")

    save_settings(
        interaction.guild.id, ticket_category=category.id, support_role=support.id
    )
    await interaction.followup.send(
        f"Ticket category: **{category.name}**\nSupport role: {support.mention}",
        ephemeral=True,
    )


@bot.tree.command(name="ticket-panel", description="Create the support ticket panel.")
@app_commands.default_permissions(administrator=True)
async def ticket_panel(interaction: discord.Interaction):
    embed = discord.Embed(
        title="Support Center",
        description=(
            "Need help? Our support team is here for you!\n\n"
            "Click the button below to create a private support ticket."
        ),
        color=0x3498DB,
    )
    embed.set_footer(text="Diamond Bot Support")

    await interaction.response.send_message(embed=embed, view=TicketPanelView())


@bot.tree.command(name="ticket-add", description="Add a member to the current ticket.")
@app_commands.describe(user="Member to add")
async def ticket_add(interaction: discord.Interaction, user: discord.Member):
    if (
        not interaction.guild
        or not isinstance(interaction.user, discord.Member)
        or not isinstance(interaction.channel, discord.TextChannel)
    ):
        return

    cursor.execute(
        "SELECT * FROM tickets WHERE channel_id = ?", (str(interaction.channel.id),)
    )
    ticket = cursor.fetchone()

    if not ticket:
        return await interaction.response.send_message(
            "This is not a ticket channel.", ephemeral=True
        )

    if (
        str(interaction.user.id) != ticket["user_id"]
        and not is_staff(interaction.user, interaction.guild.id)
    ):
        return await interaction.response.send_message(
            "You cannot manage this ticket.", ephemeral=True
        )

    await interaction.channel.set_permissions(
        user, view_channel=True, send_messages=True, read_message_history=True
    )
    await interaction.response.send_message(f"{user.mention} was added to the ticket.")


@bot.tree.command(name="ticket-remove", description="Remove a member from the current ticket.")
@app_commands.describe(user="Member to remove")
async def ticket_remove(interaction: discord.Interaction, user: discord.Member):
    if (
        not interaction.guild
        or not isinstance(interaction.user, discord.Member)
        or not isinstance(interaction.channel, discord.TextChannel)
    ):
        return

    cursor.execute(
        "SELECT * FROM tickets WHERE channel_id = ?", (str(interaction.channel.id),)
    )
    ticket = cursor.fetchone()

    if not ticket:
        return await interaction.response.send_message(
            "This is not a ticket channel.", ephemeral=True
        )

    if not is_staff(interaction.user, interaction.guild.id):
        return await interaction.response.send_message(
            "Only support staff can remove members from a ticket.", ephemeral=True
        )

    await interaction.channel.set_permissions(user, overwrite=None)
    await interaction.response.send_message(f"{user.mention} was removed from the ticket.")


@bot.tree.command(name="ticket-close", description="Close the current ticket.")
async def ticket_close(interaction: discord.Interaction):
    await interaction.response.defer()

    if (
        not interaction.guild
        or not isinstance(interaction.user, discord.Member)
        or not isinstance(interaction.channel, discord.TextChannel)
    ):
        return

    cursor.execute(
        "SELECT * FROM tickets WHERE channel_id = ?", (str(interaction.channel.id),)
    )
    ticket = cursor.fetchone()

    if not ticket:
        return await interaction.followup.send(
            "This is not a ticket channel.", ephemeral=True
        )

    if (
        str(interaction.user.id) != ticket["user_id"]
        and not is_staff(interaction.user, interaction.guild.id)
    ):
        return await interaction.followup.send(
            "You cannot close this ticket.", ephemeral=True
        )

    await interaction.followup.send(
        f"🔒 Ticket closed by {interaction.user.mention}. Deleting channel in 3 seconds..."
    )

    cursor.execute(
        "DELETE FROM tickets WHERE channel_id = ?", (str(interaction.channel.id),)
    )
    db.commit()
    bot.ticket_history.pop(interaction.channel.id, None)

    await asyncio.sleep(3)
    try:
        await interaction.channel.delete()
    except discord.HTTPException:
        pass


# ==========================================
# GLOBAL ERROR HANDLER
# ==========================================

@bot.tree.error
async def on_app_command_error(
    interaction: discord.Interaction, error: app_commands.AppCommandError
):
    print(f"Command error: {error}")
    msg = f"Command error: `{error}`"
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


# ==========================================
# START BOT
# ==========================================

if __name__ == "__main__":
    if not DISCORD_TOKEN:
        raise ValueError("Missing DISCORD_TOKEN in .env file.")
    bot.run(DISCORD_TOKEN)