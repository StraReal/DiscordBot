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
async def poll(
    interaction: discord.Interaction,
    text: app_commands.Range[str, 1, 100],
    times: app_commands.Range[int, 1, 5] = 1,
):
    await interaction.response.send_message("pong")

class FeedbackModal(discord.ui.Modal, title="Feedback"):
    subject = discord.ui.TextInput(label="Subject", max_length=100)
    details = discord.ui.TextInput(
        label="Details",
        style=discord.TextStyle.paragraph,
        required=False,
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            f"Received: {self.subject.value}",
            ephemeral=True,  # only the submitter sees it
        )

@bot.tree.command(description="Send feedback")
async def feedback(interaction: discord.Interaction):
    await interaction.response.send_modal(FeedbackModal())

bot.run(BOT_TOKEN)