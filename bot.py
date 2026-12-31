import asyncio
import json
import os
import re
import traceback
from typing import Dict, List, Optional, Tuple

import discord
from aiohttp import web
from deep_translator import GoogleTranslator
from discord import app_commands

# ==========================================
# CONFIGURACIÓN GENERAL
# ==========================================
ARCHIVO_CONFIG = "config_servidor.json"

IDIOMAS_DISPONIBLES: Dict[str, str] = {
    "es": "Español",
    "en": "Inglés (English)",
    "pt": "Portugués (Português)",
    "fr": "Francés (Français)",
    "de": "Alemán (Deutsch)",
    "it": "Italiano",
    "ja": "Japonés (日本語)",
    "ru": "Ruso (Русский)",
}

# ==========================================
# PERSISTENCIA JSON
# ==========================================
def cargar_config() -> dict:
    if not os.path.exists(ARCHIVO_CONFIG):
        return {}
    try:
        with open(ARCHIVO_CONFIG, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def guardar_config(data: dict) -> None:
    with open(ARCHIVO_CONFIG, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def obtener_guild_cfg(guild_id: int) -> dict:
    data = cargar_config()
    gid = str(guild_id)
    if gid not in data:
        data[gid] = {
            "roles_idioma": {},
            "excluidos": [],
            "espejos": {},
            "espejos_ids": [],
        }
        guardar_config(data)
    else:
        data[gid].setdefault("roles_idioma", {})
        data[gid].setdefault("excluidos", [])
        data[gid].setdefault("espejos", {})
        data[gid].setdefault("espejos_ids", [])
    return data[gid]


def actualizar_guild_cfg(guild_id: int, guild_cfg: dict) -> None:
    data = cargar_config()
    data[str(guild_id)] = guild_cfg
    guardar_config(data)


# ==========================================
# UTILIDADES DE TRADUCCIÓN Y CANALES
# ==========================================
def traducir_texto_sync(texto: str, destino: str) -> str:
    if not texto or not texto.strip():
        return texto
    try:
        return GoogleTranslator(source="auto", target=destino).translate(texto)
    except Exception as e:
        print(f"[Traducción error -> {destino}]: {e}")
        return texto


async def traducir_texto(texto: str, destino: str) -> str:
    return await asyncio.to_thread(traducir_texto_sync, texto, destino)


def limpiar_nombre_canal(nombre: str) -> str:
    limpio = nombre.strip().lower().replace(" ", "-")
    permitidos = "".join(c for c in limpio if c.isalnum() or c in "-_")
    return permitidos[:95] if permitidos else "canal"


def esta_excluido(channel: discord.abc.GuildChannel, excluidos: List[int]) -> bool:
    if channel.id in excluidos:
        return True
    if getattr(channel, "category_id", None) and channel.category_id in excluidos:
        return True
    return False


def resolver_canales_entrada(
    guild: discord.Guild, texto: str
) -> Tuple[List[discord.abc.GuildChannel], List[str]]:
    tokens = [t.strip() for t in re.split(r"[\s,]+", texto.strip()) if t.strip()]
    encontrados: List[discord.abc.GuildChannel] = []
    no_encontrados: List[str] = []
    vistos = set()

    canales_guild = list(guild.channels)

    for token in tokens:
        canal: Optional[discord.abc.GuildChannel] = None

        m_mention = re.fullmatch(r"<#(\d+)>", token)
        if m_mention:
            canal = guild.get_channel(int(m_mention.group(1)))
        elif token.isdigit():
            canal = guild.get_channel(int(token))
        else:
            nombre_buscado = token.lstrip("#").lower()
            for ch in canales_guild:
                if ch.name.lower() == nombre_buscado:
                    canal = ch
                    break

        if canal is not None:
            if canal.id not in vistos:
                vistos.add(canal.id)
                encontrados.append(canal)
        else:
            no_encontrados.append(token)

    return encontrados, no_encontrados


# ==========================================
# CLIENTE DISCORD
# ==========================================
class TraductorBot(discord.Client):
    def __init__(self, *, con_intents_privilegiados: bool = True):
        intents = discord.Intents.default()
        if con_intents_privilegiados:
            intents.message_content = True
            intents.members = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.intents_privilegiados = con_intents_privilegiados
        self._comandos_registrados = False

    async def sincronizar_comandos_guild(self, guild: discord.Guild) -> None:
        try:
            self.tree.clear_commands(guild=guild)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            print(f"Sincronizados {len(synced)} comandos en {guild.name} ({guild.id})")
        except Exception as e:
            print(f"Error sincronizando en {guild.id}: {e}")

    async def on_ready(self):
        print(f"Conectado como {self.user} (ID: {self.user.id})")
        if not self.intents_privilegiados:
            print(
                "AVISO: El bot inició sin Privileged Intents. "
                "Activa 'Message Content Intent' y 'Server Members Intent' en el Developer Portal."
            )

        # Limpia comandos globales viejos en Discord (una sola vez por arranque)
        try:
            await self.http.bulk_upsert_global_commands(self.application_id, [])
            print("Comandos globales viejos limpiados.")
        except Exception as e:
            print(f"Aviso limpiando globales: {e}")

        for guild in self.guilds:
            await self.sincronizar_comandos_guild(guild)

    async def on_guild_join(self, guild: discord.Guild):
        await self.sincronizar_comandos_guild(guild)

    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild:
            return
        if not message.content or not message.content.strip():
            return

        cfg = obtener_guild_cfg(message.guild.id)

        if message.channel.id in cfg["espejos_ids"]:
            return
        if isinstance(message.channel, discord.abc.GuildChannel) and esta_excluido(
            message.channel, cfg["excluidos"]
        ):
            return

        origen_id = str(message.channel.id)
        espejos_canal: Dict[str, int] = cfg["espejos"].get(origen_id, {})
        if not espejos_canal:
            return

        for lang_code, espejo_channel_id in espejos_canal.items():
            destino_ch = message.guild.get_channel(espejo_channel_id)
            if not isinstance(destino_ch, discord.TextChannel):
                continue

            texto_traducido = await traducir_texto(message.content, lang_code)
            if not texto_traducido:
                continue

            try:
                await destino_ch.send(texto_traducido[:2000])
            except discord.Forbidden:
                print(f"Sin permiso para escribir en canal espejo {destino_ch.id}")
            except Exception as e:
                print(f"Error enviando traducción a {destino_ch.id}: {e}")


def registrar_comandos(client: TraductorBot) -> None:
    if client._comandos_registrados:
        return
    client._comandos_registrados = True

    opciones_idiomas = [
        app_commands.Choice(name=nombre, value=codigo)
        for codigo, nombre in IDIOMAS_DISPONIBLES.items()
    ]

    # 1. /ping
    @client.tree.command(name="ping", description="Comprueba si el bot está activo.")
    async def ping(interaction: discord.Interaction):
        await interaction.response.send_message(
            f"pong ({round(client.latency * 1000)} ms)", ephemeral=True
        )

    # 2. /anadir-rol-idioma
    @client.tree.command(
        name="anadir-rol-idioma",
        description="Vincula un rol del servidor con un idioma.",
    )
    @app_commands.describe(rol="Rol del servidor", idioma="Idioma asociado al rol")
    @app_commands.choices(idioma=opciones_idiomas)
    @app_commands.checks.has_permissions(manage_roles=True)
    async def anadir_rol_idioma(
        interaction: discord.Interaction,
        rol: discord.Role,
        idioma: app_commands.Choice[str],
    ):
        cfg = obtener_guild_cfg(interaction.guild_id)
        roles_lang = cfg["roles_idioma"].setdefault(idioma.value, [])
        if rol.id not in roles_lang:
            roles_lang.append(rol.id)
        actualizar_guild_cfg(interaction.guild_id, cfg)

        await interaction.response.send_message(
            f"Rol {rol.mention} vinculado con **{idioma.name}** (`{idioma.value}`).",
            ephemeral=True,
        )

    # 3. /veridiomas
    @client.tree.command(
        name="veridiomas",
        description="Muestra los idiomas disponibles y los roles vinculados.",
    )
    async def veridiomas(interaction: discord.Interaction):
        cfg = obtener_guild_cfg(interaction.guild_id)
        lineas = []
        for codigo, nombre in IDIOMAS_DISPONIBLES.items():
            role_ids = cfg["roles_idioma"].get(codigo, [])
            menciones = [
                f"<@&{rid}>" for rid in role_ids if interaction.guild.get_role(rid)
            ]
            roles_txt = ", ".join(menciones) if menciones else "*Sin rol vinculado*"
            lineas.append(f"• **{nombre}** (`{codigo}`): {roles_txt}")

        await interaction.response.send_message("\n".join(lineas), ephemeral=True)

    # 4. /excluir-canal
    @client.tree.command(
        name="excluir-canal",
        description="Excluye o reincorpora uno o varios canales/categorías (ej: #general #general-english).",
    )
    @app_commands.describe(
        canales="Menciones (#canal), IDs o nombres separados por espacio o coma",
        excluir="True para excluir, False para volver a incluir",
    )
    @app_commands.checks.has_permissions(manage_channels=True)
    async def excluir_canal(
        interaction: discord.Interaction,
        canales: str,
        excluir: bool = True,
    ):
        guild = interaction.guild
        encontrados, no_encontrados = resolver_canales_entrada(guild, canales)

        if not encontrados:
            await interaction.response.send_message(
                f"No encontré ningún canal válido en: `{canales}`.",
                ephemeral=True,
            )
            return

        cfg = obtener_guild_cfg(guild.id)
        afectados = []

        for ch in encontrados:
            if excluir:
                if ch.id not in cfg["excluidos"]:
                    cfg["excluidos"].append(ch.id)
                cfg["espejos"].pop(str(ch.id), None)
            else:
                if ch.id in cfg["excluidos"]:
                    cfg["excluidos"].remove(ch.id)
            afectados.append(ch.mention)

        actualizar_guild_cfg(guild.id, cfg)

        estado = "excluidos" if excluir else "incluidos nuevamente"
        msg = f"Canales {estado}: {', '.join(afectados)}."
        if no_encontrados:
            msg += f"\nNo encontrados: {', '.join(f'`{x}`' for x in no_encontrados)}."

        await interaction.response.send_message(msg, ephemeral=True)

    # 5. /ver-excluidos
    @client.tree.command(
        name="ver-excluidos",
        description="Lista los canales y categorías excluidos de traducción/duplicación.",
    )
    async def ver_excluidos(interaction: discord.Interaction):
        cfg = obtener_guild_cfg(interaction.guild_id)
        if not cfg["excluidos"]:
            await interaction.response.send_message(
                "No hay canales ni categorías excluidos.", ephemeral=True
            )
            return

        items = []
        for cid in cfg["excluidos"]:
            ch = interaction.guild.get_channel(cid)
            items.append(f"• {ch.mention if ch else f'ID `{cid}`'}")

        await interaction.response.send_message(
            "**Canales/categorías excluidos:**\n" + "\n".join(items),
            ephemeral=True,
        )

    # 6. /duplicar-canales
    @client.tree.command(
        name="duplicar-canales",
        description="Crea canales espejo privados por rol y oculta el origen a roles de idioma.",
    )
    @app_commands.describe(
        idioma_base="Idioma principal del servidor (no se duplicará ese idioma)",
        ocultar_origen="Oculta los canales originales a los roles de idioma vinculados",
    )
    @app_commands.choices(idioma_base=opciones_idiomas)
    @app_commands.checks.has_permissions(manage_channels=True)
    async def duplicar_canales(
        interaction: discord.Interaction,
        idioma_base: Optional[app_commands.Choice[str]] = None,
        ocultar_origen: bool = True,
    ):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        cfg = obtener_guild_cfg(guild.id)
        base_code = idioma_base.value if idioma_base else "es"

        idiomas_objetivo: Dict[str, List[discord.Role]] = {}
        for lang_code, role_ids in cfg["roles_idioma"].items():
            if lang_code == base_code:
                continue
            roles_validos = [
                guild.get_role(rid) for rid in role_ids if guild.get_role(rid) is not None
            ]
            if roles_validos:
                idiomas_objetivo[lang_code] = roles_validos

        if not idiomas_objetivo:
            await interaction.followup.send(
                "No hay roles vinculados para otros idiomas distintos al idioma base. "
                "Usa primero `/anadir-rol-idioma`.",
                ephemeral=True,
            )
            return

        todos_roles_vinculados = set()
        for rids in cfg["roles_idioma"].values():
            todos_roles_vinculados.update(rids)

        creados = 0
        origenes_ocultos = 0

        for lang_code, roles in idiomas_objetivo.items():
            if len(guild.channels) >= 490:
                break

            nombre_cat = f"🌐 {IDIOMAS_DISPONIBLES.get(lang_code, lang_code)}"
            overwrites_cat = {
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                guild.me: discord.PermissionOverwrite(
                    view_channel=True, send_messages=True, manage_channels=True
                ),
            }

            roles_ids_actuales = {r.id for r in roles}
            for rid in todos_roles_vinculados - roles_ids_actuales:
                rol_otro = guild.get_role(rid)
                if rol_otro:
                    overwrites_cat[rol_otro] = discord.PermissionOverwrite(view_channel=False)

            for r in roles:
                overwrites_cat[r] = discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=False,
                    read_message_history=True,
                )

            try:
                categoria = discord.utils.get(guild.categories, name=nombre_cat)
                if categoria is None:
                    categoria = await guild.create_category(
                        name=nombre_cat, overwrites=overwrites_cat
                    )
                else:
                    await categoria.edit(overwrites=overwrites_cat)
            except discord.Forbidden:
                await interaction.followup.send(
                    f"Sin permisos (50013) para crear/editar la categoría **{nombre_cat}**.",
                    ephemeral=True,
                )
                return

            for canal in list(guild.text_channels):
                if len(guild.channels) >= 495:
                    break
                if canal.id in cfg["espejos_ids"]:
                    continue
                if esta_excluido(canal, cfg["excluidos"]):
                    continue

                if ocultar_origen:
                    try:
                        for rid in todos_roles_vinculados:
                            rol_vinculado = guild.get_role(rid)
                            if rol_vinculado:
                                await canal.set_permissions(
                                    rol_vinculado, view_channel=False
                                )
                        origenes_ocultos += 1
                    except discord.Forbidden:
                        pass

                origen_id = str(canal.id)
                cfg["espejos"].setdefault(origen_id, {})

                espejo_existente_id = cfg["espejos"][origen_id].get(lang_code)
                if espejo_existente_id and guild.get_channel(espejo_existente_id):
                    continue

                nombre_trad = await traducir_texto(canal.name, lang_code)
                nombre_final = f"{limpiar_nombre_canal(nombre_trad)}-{lang_code}"[:100]
                tema_trad = (
                    await traducir_texto(canal.topic, lang_code) if canal.topic else None
                )

                try:
                    nuevo_canal = await guild.create_text_channel(
                        name=nombre_final,
                        category=categoria,
                        topic=tema_trad[:1024] if tema_trad else None,
                        overwrites=overwrites_cat,
                    )
                except discord.Forbidden:
                    await interaction.followup.send(
                        f"Sin permisos (50013) para crear el canal **{nombre_final}**.",
                        ephemeral=True,
                    )
                    return

                cfg["espejos"][origen_id][lang_code] = nuevo_canal.id
                if nuevo_canal.id not in cfg["espejos_ids"]:
                    cfg["espejos_ids"].append(nuevo_canal.id)
                creados += 1
                await asyncio.sleep(0.6)

        actualizar_guild_cfg(guild.id, cfg)
        await interaction.followup.send(
            f"Listo. Canales espejo creados: **{creados}** | "
            f"Canales origen ajustados: **{origenes_ocultos}**.",
            ephemeral=True,
        )

    # 7. /idioma
    @client.tree.command(
        name="idioma",
        description="Traduce nombres y temas de canales no excluidos a un idioma.",
    )
    @app_commands.describe(idioma="Idioma destino (si se omite, detecta el de tu rol)")
    @app_commands.choices(idioma=opciones_idiomas)
    @app_commands.checks.has_permissions(manage_channels=True)
    async def idioma_cmd(
        interaction: discord.Interaction,
        idioma: Optional[app_commands.Choice[str]] = None,
    ):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        cfg = obtener_guild_cfg(guild.id)

        destino = idioma.value if idioma else None
        if not destino and isinstance(interaction.user, discord.Member):
            user_role_ids = {r.id for r in interaction.user.roles}
            for lang_code, role_ids in cfg["roles_idioma"].items():
                if user_role_ids.intersection(role_ids):
                    destino = lang_code
                    break

        if not destino:
            await interaction.followup.send(
                "Indica un `idioma` o asígnate primero un rol vinculado con `/anadir-rol-idioma`.",
                ephemeral=True,
            )
            return

        actualizados = 0
        for canal in list(guild.text_channels):
            if canal.id in cfg["espejos_ids"] or esta_excluido(canal, cfg["excluidos"]):
                continue

            nuevo_nombre = limpiar_nombre_canal(
                await traducir_texto(canal.name, destino)
            )
            nuevo_tema = (
                await traducir_texto(canal.topic, destino) if canal.topic else None
            )

            try:
                await canal.edit(
                    name=nuevo_nombre[:100],
                    topic=nuevo_tema[:1024] if nuevo_tema else None,
                )
                actualizados += 1
                await asyncio.sleep(1.2)
            except Exception as e:
                print(f"No se pudo editar {canal.id}: {e}")

        await interaction.followup.send(
            f"Canales traducidos a **{IDIOMAS_DISPONIBLES.get(destino, destino)}**: **{actualizados}**.",
            ephemeral=True,
        )

    @client.tree.error
    async def on_app_command_error(
        interaction: discord.Interaction, error: app_commands.AppCommandError
    ):
        original = getattr(error, "original", error)
        if isinstance(error, app_commands.MissingPermissions):
            msg = "No tienes permisos suficientes para usar este comando."
        elif isinstance(original, discord.Forbidden):
            msg = (
                "Discord devolvió **403 Missing Permissions**. "
                "Asigna **Administrar canales** al rol del bot y súbelo en la jerarquía."
            )
        else:
            msg = f"Error ejecutando el comando: `{error}`"

        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except discord.HTTPException as exc:
            print(f"Error enviando respuesta de error: {exc}")


# ==========================================
# SERVIDOR HTTP PARA RENDER (HEALTH CHECK)
# ==========================================
async def iniciar_web_server() -> web.AppRunner:
    app = web.Application()

    async def handle_ok(request):
        return web.Response(text="Bot activo OK")

    app.router.add_get("/", handle_ok)
    app.router.add_get("/health", handle_ok)

    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"Servidor HTTP escuchando en 0.0.0.0:{port}")
    return runner


# ==========================================
# ARRANQUE PRINCIPAL
# ==========================================
async def main():
    token = os.environ.get("DISCORD_TOKEN", "").strip()
    if not token:
        raise RuntimeError("Falta la variable de entorno DISCORD_TOKEN en Render.")

    runner = await iniciar_web_server()

    try:
        client = TraductorBot(con_intents_privilegiados=True)
        registrar_comandos(client)
        try:
            await client.start(token)
        except discord.errors.PrivilegedIntentsRequired:
            print(
                "PrivilegedIntentsRequired detectado: reintentando arranque sin intents privilegiados..."
            )
            await client.close()
            client = TraductorBot(con_intents_privilegiados=False)
            registrar_comandos(client)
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
