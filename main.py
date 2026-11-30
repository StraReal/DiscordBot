import json
import os
import discord
from discord import app_commands

BOT_TOKEN = os.environ.get("BOT_TOKEN")

if not BOT_TOKEN:
    with open("secrets.json", "r", encoding="utf-8") as f:
        BOT_TOKEN = json.load(f)["BOT_TOKEN"]

class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        await self.tree.sync()

bot = Bot()

@bot.tree.command(description="Check that the bot is alive")
async def ping(
    interaction: discord.Interaction,
):
    await interaction.response.send_message("pong")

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
        label="Votes allowed per person (1-50, 0 means no limit)",
        default="1",
        max_length=2,
    )


    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            f"Received: {self.subject.value}",
            ephemeral=True,  # only the submitter sees it
        )

@bot.tree.command(description="Create poll")
async def poll(interaction: discord.Interaction,
               anonymous : bool = False,
               winners_amount : int = 1):
    await interaction.response.send_modal(PollModal())

bot.run(BOT_TOKEN)