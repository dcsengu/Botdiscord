import asyncio
import os
import random
import re
import aiohttp
from aiohttp import web

import discord
from discord import app_commands

class Bot(discord.Client):
    def __init__(self):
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

# Instancia global
bot = Bot()

@bot.tree.command(name="ping", description="Comprueba si el bot está activo.")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message(
        f"Pong! Latencia: {round(bot.latency * 1000)} ms",
        ephemeral=True
    )

@bot.tree.command(name="porn", description="Elige una categoría y recibe un video aleatorio.")
async def porn_command(interaction: discord.Interaction):
    categorias = ["anal", "blowjob", "creampie", "ebony", "fisting", "gaming", "hentai", "lesbian", "mature", "milf", "orgy", "pov", "threesome", "teen", "hardcore"]
    
    class CategoriaSelect(discord.ui.Select):
        def __init__(self):
            options = [discord.SelectOption(label=c.capitalize(), value=c) for c in categorias]
            super().__init__(placeholder="Elige una categoría...", options=options)

        async def callback(self, interaction: discord.Interaction):
            cat = self.values[0]
            url = f"https://iporntv.net/t/{cat}/"
            await interaction.response.defer(thinking=True)
            
            videos = await obtener_videos(url)
            if not videos:
                # Mensaje de depuración útil
                await interaction.followup.send(f"No se encontraron videos para '{cat}'. Verifica la consola de Render para ver detalles del error de scraping.")
                return
            
            elegido = random.choice(videos)
            embed = discord.Embed(title=f"Video: {elegido['titulo']}", url=elegido['url'], color=discord.Color.purple())
            embed.set_image(url="https://via.placeholder.com/640x360.png?text=Click+en+el+título")
            await interaction.followup.send(embed=embed)

    view = discord.ui.View(timeout=60)
    view.add_item(CategoriaSelect())
    await interaction.response.send_message("Selecciona una categoría:", view=view, ephemeral=False)

@bot.tree.command(name="pornroblox", description="Muestra un video aleatorio de Roblox.")
async def porn_roblox_command(interaction: discord.Interaction):
    await interaction.response.send_message("Buscando videos de Roblox...", ephemeral=False)
    
    # URL específica de Roblox
    url_roblox = "https://iporntv.net/t/roblox/"
    videos = await obtener_videos(url_roblox)
    
    if not videos:
        await interaction.followup.send("No se pudieron cargar los videos de Roblox. Revisa los logs de Render para ver si hubo un error de conexión o estructura HTML.")
        return
    
    elegido = random.choice(videos)
    embed = discord.Embed(title=f"Roblox Video: {elegido['titulo']}", url=elegido['url'], color=discord.Color.red())
    embed.description = "Haz clic en el título para ver el video."
    await interaction.followup.send(embed=embed)

async def obtener_videos(url: str) -> list:
    """Extrae videos de una URL específica usando aiohttp con headers básicos."""
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
    }
    
    async with aiohttp.ClientSession() as session:
        try:
            async with session.get(url, headers=headers) as response:
                if response.status == 200:
                    html = await response.text()
                    
                    # Regex más flexible para encontrar enlaces a videos
                    # Busca <a href="/v/..." o <a href="...html"
                    patrones = re.findall(r'<a[^>]+href="(/v/[^"]+|[^"]+\.html)"[^>]*>(.*?)</a>', html)
                    
                    videos = []
                    for link, titulo in patrones:
                        # Limpiar el título de etiquetas HTML anidadas
                        titulo_limpio = re.sub('<[^<]+>', '', titulo).strip()
                        
                        # Filtrar títulos válidos
                        if titulo_limpio and len(titulo_limpio) > 5:
                            # Construir URL completa si es relativa
                            if link.startswith('/'):
                                full_link = f"https://iporntv.net{link}"
                            else:
                                full_link = link
                            
                            videos.append({"titulo": titulo_limpio, "url": full_link})
                    
                    return videos
                else:
                    print(f"Error HTTP al acceder a {url}: {response.status}")
                    return []
        except Exception as e:
            print(f"Error de conexión al intentar obtener {url}: {e}")
            return []

async def iniciar_web():
    app = web.Application()
    async def ok(request):
        return web.Response(text="ok")
    app.router.add_get("/", ok)
    app.router.add_get("/health", ok)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    return runner

async def main():
    token = os.environ.get("DISCORD_TOKEN", "").strip()
    if not token:
        raise ValueError("Falta la variable de entorno DISCORD_TOKEN")

    runner = await iniciar_web()

    try:
        await bot.start(token)
    finally:
        await runner.cleanup()

if __name__ == "__main__":
    asyncio.run(main())
