import asyncio
import os
import random
import re
import aiohttp
from aiohttp import web

import discord
from discord import app_commands

# 1. Definimos la clase primero
class Bot(discord.Client):
    def __init__(self, **kwargs):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def on_ready(self):
        for guild in self.guilds:
            try:
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
            except Exception as e:
                print(f"Error syncing with {guild.name}: {e}")

# 2. Creamos la instancia de bot DESPUÉS de definir la clase
bot = Bot()

# 3. Ahora sí puedes usar @bot.tree.command sin errores
@bot.tree.command(name="ping", description="Comprueba si el bot está activo.")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message(
        f"Pong! Latencia: {round(bot.latency * 1000)} ms",
        ephemeral=True
    )

@bot.tree.command(name="porn", description="Elige una categoría y recibe un video aleatorio.")
async def porn_command(interaction: discord.Interaction):
    categorias = ["anal", "blowjob", "creampie", "cumshot", "facial", "gangbang", 
                  "lesbian", "mature", "milf", "orgy", "pov", "rough", "teen", 
                  "threesome", "voyeur"]
    
    # Elige una categoría al azar
    categoria = random.choice(categorias)
    url_base = f"https://www.eporner.com/browse-videos/{categoria}/"
    
    await interaction.response.send_message(
        f"Aquí tienes un video de **{categoria}**:\n\n{url_base}",
        ephemeral=False
    )

# 4. Ejecución final
try:
    token = os.getenv('DISCORD_TOKEN')
    if not token:
        raise ValueError("Falta la variable de entorno DISCORD_TOKEN")
    
    bot.run(token)
except Exception as e:
    print(f"Error al iniciar el bot: {e}")
