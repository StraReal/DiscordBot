import json
import os
import discord
from discord import app_commands

with open("secrets.json", 'r', encoding='utf-8') as f:
    secrets = json.load(f)

BOT_TOKEN = secrets["BOT_TOKEN"]


class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        await self.tree.sync()

bot = Bot()

@bot.tree.command(description="Check that the bot is alive")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message("pong")

bot.run(BOT_TOKEN)