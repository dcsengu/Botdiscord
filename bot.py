import asyncio
import os
import traceback

import discord
from aiohttp import web
from discord import app_commands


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
        print(f"[online] {self.user}")
        if self._sync_hecho:
            return
        self._sync_hecho = True
        for guild in self.guilds:
            try:
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
            except Exception as e:
                print(f"[sync-err {guild.id}]: {e}")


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
        client = Bot(con_intents=True)

        @client.tree.command(name="ping", description="Comprueba si el bot está activo.")
        async def ping(interaction: discord.Interaction):
            await interaction.response.send_message(
                f"Activo — `{round(client.latency * 1000)} ms`",
                ephemeral=True,
            )

        try:
            await client.start(token)
        except discord.errors.PrivilegedIntentsRequired:
            await client.close()
            client = Bot(con_intents=False)

            @client.tree.command(name="ping", description="Comprueba si el bot está activo.")
            async def ping_fallback(interaction: discord.Interaction):
                await interaction.response.send_message(
                    f"Activo — `{round(client.latency * 1000)} ms`",
                    ephemeral=True,
                )

            await client.start(token)
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception:
        traceback.print_exc()
