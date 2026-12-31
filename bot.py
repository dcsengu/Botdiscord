import os
import discord
from discord import app_commands

intents = discord.Intents.default()
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)

@tree.command(name="ping", description="Responde pong")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message("pong")

@client.event
async def on_ready():
    await tree.sync()
    print(f"Conectado como {client.user}")

token = os.environ.get("8d970dcc550b583936eca22cdcdd45ec68d2ab1c762541c6a48610257c43c5f7")
if not token:
    raise RuntimeError("Falta configurar DISCORD_TOKEN en Environment Variables")

client.run(token)
