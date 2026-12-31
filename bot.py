import asyncio
import os
import random
import traceback

import discord
from discord import app_commands
from aiohttp import web
from bs4 import BeautifulSoup
import requests

# Configuración de cabeceras para simular un navegador y evitar bloqueos básicos
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
}

class Bot(discord.Client):
    def __init__(self, *, con_intents: bool = True):
        intents = discord.Intents.default()
        if con_intents:
            intents.message_content = True
            intents.members = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self._sync_hecho = False

    async def on_ready(self):
        if self._sync_hecho:
            return
        self._sync_hecho = True
        print(f"{self.user} se ha conectado.")
        
        # Sincronizar comandos a todos los servidores donde esté el bot
        for guild in self.guilds:
            try:
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
                print(f"Comandos sincronizados en: {guild.name}")
            except Exception as e:
                print(f"Error al sync en {guild.name}: {e}")

    async def fetch_video_from_iporntv_category(self, category_slug):
        """
        Busca videos en iPornTV usando la categoría slug.
        Ejemplo: roblox -> https://iporntv.net/t/roblox/
        """
        url = f"https://iporntv.net/t/{category_slug}/"
        try:
            response = requests.get(url, headers=HEADERS, timeout=10)
            response.raise_for_status()
            soup = BeautifulSoup(response.text, 'html.parser')
            
            # Buscar elementos que contengan enlaces a videos
            # En iPornTV, los videos suelen estar en etiquetas <a> dentro de listas o grids
            # Buscamos enlaces que apunten a /video/ o tengan atributos de título
            video_links = []
            
            # Intento genérico: buscar todas las etiquetas <a> que tengan href y texto relevante
            # Esto puede variar según la estructura exacta del HTML actualizado
            links = soup.find_all('a', href=True)
            
            for link in links:
                href = link['href']
                if '/video/' in href or ('/t/' not in href and 'category' not in href.lower()):
                    title = link.get_text(strip=True)
                    if title and len(title) > 5: # Filtrar títulos muy cortos
                        video_links.append((title, href))
            
            if video_links:
                return random.choice(video_links)
                
        except Exception as e:
            print(f"Error scrapeando {url}: {e}")
        return None

    async def fetch_roblox_videos(self):
        """
        Función específica para Roblox como pediste.
        Usa la URL directa de la categoría roblox en iPornTV.
        """
        url = "https://iporntv.net/t/roblox/"
        try:
            response = requests.get(url, headers=HEADERS, timeout=10)
            response.raise_for_status()
            soup = BeautifulSoup(response.text, 'html.parser')
            
            video_items = []
            
            # Estructura típica de iPornTV: 
            # Buscamos elementos que parezcan tarjetas de video. 
            # A menudo son <div> con clases como 'item' o 'video-item'
            # O simplemente buscamos enlaces <a> dentro de contenedores específicos
            
            # Método robusto: Buscar todos los enlaces que contengan 'roblox' o estén en la página de roblox
            # Y que lleven a un video específico
            all_links = soup.find_all('a', href=True)
            
            candidates = []
            for link in all_links:
                href = link['href']
                text = link.get_text(strip=True)
                # Filtramos para quedarnos solo con enlaces a videos individuales
                if '/video/' in href and text:
                    candidates.append((text, href))
            
            if candidates:
                return random.choice(candidates)
                
        except Exception as e:
            print(f"Error scrapeando Roblox: {e}")
        return None

    @discord.app_commands.command(name="pornroblox", description="Muestra un video porno aleatorio de Roblox")
    async def pornroblox(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        
        result = await self.fetch_roblox_videos()
        
        if result:
            title, url = result
            embed = discord.Embed(
                title=f"🎮 {title}",
                url=url,
                color=discord.Color.purple()
            )
            embed.set_footer(text="Enlace directo a iPornTV")
            await interaction.followup.send(embed=embed)
        else:
            await interaction.followup.send("No pude encontrar un video de Roblox ahora mismo. 😔")

    @discord.app_commands.command(name="porn", description="Muestra un video porno aleatorio de una categoría")
    @discord.app_commands.describe(categoria="Nombre de la categoría (ej: anal, lesbiana, amateur)")
    async def porn(self, interaction: discord.Interaction, categoria: str):
        await interaction.response.defer(thinking=True)
        
        # Normalizamos la categoría a minúsculas y espacios
        cat_slug = categoria.lower().replace(" ", "-")
        
        result = await self.fetch_video_from_iporntv_category(cat_slug)
        
        if result:
            title, url = result
            embed = discord.Embed(
                title=f"🔥 Categoría: {categoria.capitalize()}",
                description=title,
                url=url,
                color=discord.Color.red()
            )
            await interaction.followup.send(embed=embed)
        else:
            # Fallback: Si la categoría no tiene su propia página, buscamos en la home por título
            # Esto es más lento pero más flexible
            fallback_result = await self.search_by_title_in_home(categoria)
            if fallback_result:
                title, url = fallback_result
                embed = discord.Embed(
                    title=f"🔍 Resultado para: {categoria}",
                    description=title,
                    url=url,
                    color=discord.Color.orange()
                )
                await interaction.followup.send(embed=embed)
            else:
                await interaction.followup.send(f"No encontré nada para '{categoria}'. Intenta otra cosa.")

    async def search_by_title_in_home(self, query):
        """
        Búsqueda básica en la página principal si la categoría no existe directamente.
        """
        url = "https://iporntv.net/"
        try:
            response = requests.get(url, headers=HEADERS, timeout=10)
            response.raise_for_status()
            soup = BeautifulSoup(response.text, 'html.parser')
            
            links = soup.find_all('a', href=True)
            matches = []
            query_lower = query.lower()
            
            for link in links:
                href = link['href']
                text = link.get_text(strip=True).lower()
                if '/video/' in href and query_lower in text:
                    matches.append((link.get_text(strip=True), href))
            
            if matches:
                return random.choice(matches)
        except Exception:
            pass
        return None

async def iniciar_web() -> web.AppRunner:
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
        raise RuntimeError("Falta DISCORD_TOKEN en variables de entorno.")

    runner = await iniciar_web()
    try:
        while True:
            client = Bot(con_intents=True)

            # Registrar comandos aquí también si se reinicia el loop
            # Nota: Los decoradores ya los registran, pero es bueno tenerlos visibles
            
            try:
                await client.start(token, reconnect=True)
            except discord.errors.PrivilegedIntentsRequired:
                await client.close()
                client = Bot(con_intents=False)
                await client.start(token, reconnect=True)
            except Exception:
                traceback.print_exc()
            finally:
                if not client.is_closed():
                    await client.close()

            await asyncio.sleep(5)
    finally:
        await runner.cleanup()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
