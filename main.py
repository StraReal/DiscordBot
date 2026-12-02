import asyncio
import collections
import datetime
import io
import json
import os
import time

import discord
from discord import app_commands
from discord.ext import tasks

BOT_TOKEN = os.environ.get("BOT_TOKEN")

if not BOT_TOKEN:
    with open("secrets.json", "r", encoding="utf-8") as f:
        BOT_TOKEN = json.load(f)["BOT_TOKEN"]

STORAGE_MARKER = "[bot-storage]"  # replaces STATS_CHANNEL_NAME

MAX_OPTIONS = 10
MAX_HOURS = 720

# per-poll mutex so concurrent button presses don't overwrite each other.
# Locks are not state: losing them on restart loses nothing.
poll_locks = collections.defaultdict(asyncio.Lock)


class Bot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        self.add_dynamic_items(VoteButton)

        daily_snapshot.start()
        close_expired_polls.start()

        print("Starting command sync...")

        synced = await self.tree.sync()

        print(f"Successfully synced {len(synced)} commands:")
        for command in synced:
            print(f"- /{command.name}")


bot = Bot()


@bot.tree.command(description="Answers pong")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message("pong")


# stats channel + snapshots

def find_stats_channel(guild: discord.Guild):
    for ch in guild.text_channels:
        if ch.topic and STORAGE_MARKER in ch.topic:
            return ch
    return None

async def load_config(channel):
    """Pinned message {"type":"config","roles":[ids]} -> (message | None, dict)"""
    for msg in await channel.pins():
        if msg.author == bot.user:
            try:
                data = json.loads(msg.content)
            except ValueError:
                continue
            if data.get("type") == "config":
                return msg, data
    return None, {"type": "config", "roles": []}


async def save_config(channel, msg, cfg):
    content = json.dumps(cfg, separators=(",", ":"))
    if msg is None:
        msg = await channel.send(content)
        await msg.pin()
    else:
        await msg.edit(content=content)


async def take_snapshot(guild: discord.Guild):
    channel = find_stats_channel(guild)
    if channel is None:
        return
    if not guild.chunked:
        await guild.chunk()

    _, cfg = await load_config(channel)
    counts = {}
    for role_id in cfg["roles"]:
        role = guild.get_role(role_id)
        if role is not None:
            counts[str(role_id)] = len(role.members)

    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    content = json.dumps(
        {"type": "snapshot", "day": today, "total": guild.member_count, "roles": counts},
        separators=(",", ":"),
    )

    async for msg in channel.history(limit=50):
        if msg.author == bot.user:
            try:
                data = json.loads(msg.content)
            except ValueError:
                continue
            if data.get("type") == "snapshot" and data.get("day") == today:
                await msg.edit(content=content)
                return
    await channel.send(content)


@tasks.loop(time=datetime.time(hour=0, tzinfo=datetime.timezone.utc))
async def daily_snapshot():
    for guild in bot.guilds:
        await take_snapshot(guild)


@daily_snapshot.before_loop
async def _snapshot_wait():
    await bot.wait_until_ready()


# polls
# Each poll has a record message in the stats channel: a pinned message whose
# content is a small header {"type":"poll","end":ts,"closed":bool} and whose
# poll.json attachment holds the full state, including votes.
# Pinned = open. The header carries `end` so the expiry loop only downloads
# the attachment when a poll is actually due.

def header(state):
    return json.dumps(
        {"type": "poll", "end": state["end"], "closed": state["closed"]},
        separators=(",", ":"),
    )


def state_file(state):
    data = json.dumps(state, separators=(",", ":")).encode()
    return discord.File(io.BytesIO(data), filename="poll.json")


async def write_state(rec, state):
    await rec.edit(content=header(state), attachments=[state_file(state)])


async def read_state(rec):
    return json.loads(await rec.attachments[0].read())


async def fetch_record(guild, rec_id):
    channel = find_stats_channel(guild)
    if channel is None:
        return None
    try:
        rec = await channel.fetch_message(rec_id)
    except discord.NotFound:
        return None
    if rec.author != bot.user or not rec.attachments:
        return None
    return rec


def tally(state):
    counts = [0] * len(state["options"])
    for chosen in state["votes"].values():
        for i in chosen:
            counts[i] += 1
    return counts


def pick_winners(state):
    counts = tally(state)
    n = min(state["winners"], len(counts))
    cut = sorted(counts, reverse=True)[n - 1]
    return [i for i, c in enumerate(counts) if c >= cut and c > 0]


def mention_list(ids, shown=6):
    text = " ".join(f"<@{u}>" for u in ids[:shown])
    if len(ids) > shown:
        text += f" +{len(ids) - shown} more"
    return text


def render_embed(state):
    closed = state["closed"]
    counts = tally(state)
    total = sum(counts)

    parts = []
    if state["details"]:
        parts.append(state["details"])
    for i, opt in enumerate(state["options"]):
        share = counts[i] / total if total else 0
        filled = round(share * 10)
        bar = "█" * filled + "░" * (10 - filled)
        parts.append(f"**{i + 1}. {opt}**\n{bar} {counts[i]} ({share:.0%})")

    embed = discord.Embed(
        title=("🔒 " if closed else "") + state["question"],
        description="\n\n".join(parts),
        colour=discord.Colour.dark_grey() if closed else discord.Colour.blurple(),
    )
    embed.add_field(
        name="Ended" if closed else "Ends",
        value=f"<t:{state['end']}:{'f' if closed else 'R'}>",
        inline=False,
    )

    if closed:
        won = pick_winners(state)
        name = "Winner" if len(won) == 1 else "Winners"
        if len(won) > state["winners"]:
            name += " (tie)"
        embed.add_field(
            name=name,
            value=", ".join(f"{i + 1}. {state['options'][i]}" for i in won) or "No votes",
            inline=False,
        )
        if not state["anonymous"]:
            for i, opt in enumerate(state["options"]):
                ids = [u for u, chosen in state["votes"].items() if i in chosen]
                if ids:
                    embed.add_field(
                        name=f"{i + 1}. {opt}"[:256], value=mention_list(ids), inline=False
                    )

    rules = [
        f"Votes per person: {state['limit']}",
        "Anonymous" if state["anonymous"] else "Public votes",
        f"Winners: {state['winners']}",
    ]
    embed.set_footer(text=" · ".join(rules))
    return embed


class VoteButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"poll:(?P<rec>[0-9]+):(?P<idx>[0-9]+)",
):
    def __init__(self, rec_id: int, idx: int, label: str = "?"):
        super().__init__(
            discord.ui.Button(
                label=label,
                style=discord.ButtonStyle.primary,
                custom_id=f"poll:{rec_id}:{idx}",
            )
        )
        self.rec_id = rec_id
        self.idx = idx

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(int(match["rec"]), int(match["idx"]), item.label or "?")

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        async with poll_locks[self.rec_id]:
            rec = await fetch_record(interaction.guild, self.rec_id)
            if rec is None:
                await interaction.followup.send("Poll data not found.", ephemeral=True)
                return
            state = await read_state(rec)
            if state["closed"] or time.time() >= state["end"]:
                await interaction.followup.send("This poll is closed.", ephemeral=True)
                return

            uid = str(interaction.user.id)
            mine = state["votes"].get(uid, [])
            if self.idx in mine:
                mine.remove(self.idx)
            elif state["limit"] == 1:
                mine = [self.idx]  # single-vote polls: clicking another option switches
            elif len(mine) >= state["limit"]:
                await interaction.followup.send(
                    f"You've used all {state['limit']} votes. Click one of your "
                    "choices again to remove it first.",
                    ephemeral=True,
                )
                return
            else:
                mine.append(self.idx)

            if mine:
                state["votes"][uid] = mine
            else:
                state["votes"].pop(uid, None)

            await write_state(rec, state)
            await interaction.message.edit(embed=render_embed(state))
            picked = ", ".join(str(i + 1) for i in sorted(mine)) or "none"
            await interaction.followup.send(f"Your votes: {picked}", ephemeral=True)


async def close_poll(guild: discord.Guild, rec: discord.Message):
    async with poll_locks[rec.id]:
        state = await read_state(rec)
        if not state["closed"]:
            state["closed"] = True
            await write_state(rec, state)
        try:
            await rec.unpin()
        except discord.HTTPException:
            pass

        channel = guild.get_channel_or_thread(state["channel_id"])
        if channel is not None:
            try:
                msg = await channel.fetch_message(state["message_id"])
                await msg.edit(embed=render_embed(state), view=None)
            except (discord.NotFound, discord.Forbidden):
                pass  # poll message deleted or not editable; record is closed anyway


@tasks.loop(minutes=1)
async def close_expired_polls():
    now = int(time.time())
    for guild in bot.guilds:
        channel = find_stats_channel(guild)
        if channel is None:
            continue
        for rec in await channel.pins():
            if rec.author != bot.user:
                continue
            try:
                head = json.loads(rec.content)
            except ValueError:
                continue
            if head.get("type") == "poll" and head.get("end", 0) <= now:
                await close_poll(guild, rec)


@close_expired_polls.before_loop
async def _close_wait():
    await bot.wait_until_ready()


class PollModal(discord.ui.Modal, title="Create Poll"):
    subject = discord.ui.TextInput(label="Question", max_length=100)
    options = discord.ui.TextInput(
        label="Options (one line per option)",
        style=discord.TextStyle.paragraph,
        required=False,
    )
    duration = discord.ui.TextInput(
        label="Duration of the poll (hours)",
        default="24",
        max_length=3,
    )
    details = discord.ui.TextInput(
        label="Details",
        style=discord.TextStyle.paragraph,
        required=False,
    )
    votes_each = discord.ui.TextInput(
        label="Votes per person (0 = no limit)",
        default="1",
        max_length=2,
    )

    def __init__(self, anonymous: bool, winners_amount: int):
        super().__init__()
        self.anonymous = anonymous
        self.winners_amount = winners_amount

    async def on_submit(self, interaction: discord.Interaction):
        async def fail(text):
            await interaction.response.send_message(text, ephemeral=True)

        options = [l.strip()[:80] for l in self.options.value.splitlines() if l.strip()]
        if not options:
            options = ["Yes", "No"]
        if len(options) < 2:
            return await fail("A poll needs at least 2 options.")
        if len(options) > MAX_OPTIONS:
            return await fail(f"At most {MAX_OPTIONS} options.")

        try:
            hours = int(self.duration.value)
            votes_each = int(self.votes_each.value)
        except ValueError:
            return await fail("Duration and votes per person must be whole numbers.")
        if not 1 <= hours <= MAX_HOURS:
            return await fail(f"Duration must be between 1 and {MAX_HOURS} hours.")
        if votes_each < 0:
            return await fail("Votes per person can't be negative.")

        stats = find_stats_channel(interaction.guild)
        if stats is None:
            return await fail("No storage channel set. An admin must run /set_bot_storage first.")

        await interaction.response.defer(ephemeral=True)

        limit = votes_each if 0 < votes_each <= len(options) else len(options)
        state = {
            "question": self.subject.value.strip(),
            "details": self.details.value.strip()[:800],
            "options": options,
            "end": int(time.time()) + hours * 3600,
            "limit": limit,
            "winners": min(self.winners_amount, len(options)),
            "anonymous": self.anonymous,
            "closed": False,
            "channel_id": interaction.channel_id,
            "message_id": 0,
            "votes": {},
        }

        rec = await stats.send(content=header(state), file=state_file(state))
        view = discord.ui.View(timeout=None)
        for i, opt in enumerate(options):
            view.add_item(VoteButton(rec.id, i, f"{i + 1}. {opt}"[:80]))

        try:
            poll_msg = await interaction.channel.send(embed=render_embed(state), view=view)
        except discord.HTTPException:
            await rec.delete()
            await interaction.followup.send(
                "I can't post in this channel (need Send Messages + Embed Links).",
                ephemeral=True,
            )
            return

        state["message_id"] = poll_msg.id
        await write_state(rec, state)
        await rec.pin()
        await interaction.followup.send("Poll created.", ephemeral=True)


@bot.tree.command(description="Create poll")
@app_commands.guild_only()
async def poll(
    interaction: discord.Interaction,
    anonymous: bool = False,
    winners_amount: app_commands.Range[int, 1, MAX_OPTIONS] = 1,
):
    await interaction.response.send_modal(PollModal(anonymous, winners_amount))


def parse_own(msg):
    """JSON content of a bot-authored message, or None."""
    if msg.author != bot.user:
        return None
    try:
        return json.loads(msg.content)
    except ValueError:
        return None


def with_marker(topic):
    return ((topic or "").rstrip() + " " + STORAGE_MARKER).strip()[:1024]


def without_marker(topic):
    return (topic or "").replace(STORAGE_MARKER, "").strip()


@bot.tree.command(description="Set the channel the bot uses as storage")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
async def set_bot_storage(interaction: discord.Interaction, channel: discord.TextChannel):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    need = ["view_channel", "send_messages", "read_message_history",
            "attach_files", "manage_messages", "manage_channels"]
    perms = channel.permissions_for(guild.me)
    missing = [p for p in need if not getattr(perms, p)]
    if missing:
        await interaction.followup.send(
            f"I'm missing these permissions in {channel.mention}: {', '.join(missing)}",
            ephemeral=True,
        )
        return

    old = find_stats_channel(guild)
    if old == channel:
        await interaction.followup.send("That's already the storage channel.", ephemeral=True)
        return

    copied = 0
    if old is not None:
        # Open polls are keyed on record message IDs in the old channel and
        # their buttons can't be re-pointed, so refuse to move under them.
        for rec in await old.pins():
            head = parse_own(rec)
            if head and head.get("type") == "poll" and not head.get("closed"):
                await interaction.followup.send(
                    "There are open polls stored in the current channel. "
                    "Wait for them to close, then run this again.",
                    ephemeral=True,
                )
                return

        # carry over the tracked-roles config and snapshot history
        old_cfg_msg, cfg = await load_config(old)
        new_cfg_msg, _ = await load_config(channel)
        if old_cfg_msg is not None and new_cfg_msg is None:
            await save_config(channel, None, cfg)

        async for msg in old.history(limit=None, oldest_first=True):
            data = parse_own(msg)
            if data and data.get("type") == "snapshot":
                await channel.send(msg.content)
                copied += 1

    await channel.edit(topic=with_marker(channel.topic))
    if old is not None:
        try:
            await old.edit(topic=without_marker(old.topic))
        except discord.HTTPException:
            pass  # if the old marker stays, two channels are marked; first match wins

    note = f"Storage is now {channel.mention}."
    if old is not None:
        note += f" Copied config and {copied} snapshots from {old.mention}, which is left untouched."
    if channel.permissions_for(guild.default_role).view_channel:
        note += "\n⚠️ @everyone can see this channel. Poll votes and stats are stored here in plain JSON."
    await interaction.followup.send(note, ephemeral=True)

@bot.tree.command(description="Sync Commands")
@app_commands.guild_only()
async def sync_commands(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    
    try:
        synced = await interaction.client.tree.sync()

        await interaction.followup.send(
            f"Successfully synced {len(synced)} commands!",
            ephemeral=True
        )

    except discord.HTTPException as e:
        await interaction.followup.send(
            f"Failed to sync commands: {e}",
            ephemeral=True
        )

bot.run(BOT_TOKEN)