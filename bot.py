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

IDIOMAS_DISPONIBLES: Dict[str, Tuple[str, str]] = {
    "es": ("Español", "🇪🇸"),
    "en": ("Inglés (English)", "🇺🇸"),
    "pt": ("Portugués (Português)", "🇧🇷"),
    "fr": ("Francés (Français)", "🇫🇷"),
    "de": ("Alemán (Deutsch)", "🇩🇪"),
    "it": ("Italiano", "🇮🇹"),
    "ja": ("Japonés (日本語)", "🇯🇵"),
    "ru": ("Ruso (Русский)", "🇷🇺"),
}

CODIGOS_IDIOMA = tuple(IDIOMAS_DISPONIBLES.keys())

COLOR_PRIMARIO = 0x5865F2
COLOR_EXITO = 0x23A55A
COLOR_AVISO = 0xF0B232
COLOR_ERROR = 0xDA373C


def crear_embed(
    titulo: str,
    descripcion: str = "",
    color: int = COLOR_PRIMARIO,
    guild: Optional[discord.Guild] = None,
) -> discord.Embed:
    emb = discord.Embed(title=titulo, description=descripcion, color=color)
    if guild and guild.icon:
        emb.set_thumbnail(url=guild.icon.url)
    emb.set_footer(text="Traductor Mirror • Webhooks + Render")
    return emb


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
            "mensajes_traducidos": {},
        }
        guardar_config(data)
    else:
        data[gid].setdefault("roles_idioma", {})
        data[gid].setdefault("excluidos", [])
        data[gid].setdefault("espejos", {})
        data[gid].setdefault("espejos_ids", [])
        data[gid].setdefault("mensajes_traducidos", {})
    return data[gid]


def actualizar_guild_cfg(guild_id: int, guild_cfg: dict) -> None:
    data = cargar_config()
    data[str(guild_id)] = guild_cfg
    guardar_config(data)


# ==========================================
# UTILIDADES DE TRADUCCIÓN, WEBHOOKS Y CANALES
# ==========================================
def traducir_texto_sync(texto: str, destino: str) -> Optional[str]:
    if not texto or not texto.strip():
        return None
    try:
        traducido = GoogleTranslator(source="auto", target=destino).translate(texto)
        return traducido if traducido else None
    except Exception as e:
        print(f"[Traducción error -> {destino}]: {e}")
        return None


async def traducir_texto(texto: str, destino: str) -> Optional[str]:
    return await asyncio.to_thread(traducir_texto_sync, texto, destino)


async def obtener_o_crear_webhook(canal: discord.TextChannel) -> Optional[discord.Webhook]:
    try:
        webhooks = await canal.webhooks()
        propio = discord.utils.get(webhooks, name="MirrorTraductor")
        if propio:
            return propio
        return await canal.create_webhook(name="MirrorTraductor")
    except discord.Forbidden:
        return None
    except Exception as e:
        print(f"[Webhook error en {canal.id}]: {e}")
        return None


async def enviar_traduccion_webhook(
    destino_ch: discord.TextChannel,
    autor_nombre: str,
    avatar_url: str,
    texto: str,
    lang_code: str,
    *,
    permitir_fallback_sin_traducir: bool = False,
) -> bool:
    texto_traducido = await traducir_texto(texto, lang_code)
    if not texto_traducido:
        if not permitir_fallback_sin_traducir:
            return False
        texto_traducido = texto

    contenido = texto_traducido[:2000]
    webhook = await obtener_o_crear_webhook(destino_ch)

    if webhook:
        await webhook.send(
            content=contenido,
            username=autor_nombre[:80],
            avatar_url=avatar_url,
            wait=False,
        )
    else:
        await destino_ch.send(f"**{autor_nombre}:** {contenido}")
    return True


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
        if message.author.bot or message.webhook_id is not None or not message.guild:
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

        avatar_url = message.author.display_avatar.url
        autor_nombre = message.author.display_name

        for lang_code, espejo_channel_id in espejos_canal.items():
            destino_ch = message.guild.get_channel(espejo_channel_id)
            if not isinstance(destino_ch, discord.TextChannel):
                continue

            try:
                enviado = await enviar_traduccion_webhook(
                    destino_ch=destino_ch,
                    autor_nombre=autor_nombre,
                    avatar_url=avatar_url,
                    texto=message.content,
                    lang_code=lang_code,
                    permitir_fallback_sin_traducir=False,
                )
                if not enviado:
                    print(f"[Aviso] No se tradujo mensaje a '{lang_code}' en {destino_ch.id}")
            except discord.Forbidden:
                print(f"Sin permiso para escribir/webhook en canal espejo {destino_ch.id}")
            except Exception as e:
                print(f"Error enviando traducción a {destino_ch.id}: {e}")


def registrar_comandos(client: TraductorBot) -> None:
    if client._comandos_registrados:
        return
    client._comandos_registrados = True

    opciones_idiomas = [
        app_commands.Choice(name=f"{bandera} {nombre}", value=codigo)
        for codigo, (nombre, bandera) in IDIOMAS_DISPONIBLES.items()
    ]

    # 1. /ayuda
    @client.tree.command(
        name="ayuda",
        description="Muestra lo que puede hacer el bot y sus comandos.",
    )
    async def ayuda(interaction: discord.Interaction):
        embed = crear_embed(
            "🌐 Panel de Comandos — Traductor Mirror",
            "Espejos con Webhooks (mismo nombre y avatar en el idioma destino), historial previo y control de permisos.",
            COLOR_PRIMARIO,
            interaction.guild,
        )
        embed.add_field(
            name="⚙️ Configuración",
            value=(
                "`/anadir-rol-idioma` — Vincula un rol a un idioma.\n"
                "`/veridiomas` — Lista los 8 idiomas y roles activos.\n"
                "`/excluir-canal` — Excluye/incluye canales o categorías (múltiples).\n"
                "`/ver-excluidos` — Muestra lo excluido."
            ),
            inline=False,
        )
        embed.add_field(
            name="🪞 Espejos y Traducción",
            value=(
                "`/duplicar-canales` — Crea espejos (categoría auto o separadas por coma), permisos cruzados y copia historial.\n"
                "`/eliminar-duplicados` — Borra todos los espejos y limpia el registro.\n"
                "`/idioma` — Traduce nombres y temas de canales no excluidos.\n"
                "`/ping` — Estado y latencia del bot."
            ),
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # 2. /ping
    @client.tree.command(name="ping", description="Comprueba si el bot está activo.")
    async def ping(interaction: discord.Interaction):
        ms = round(client.latency * 1000)
        embed = crear_embed(
            "🏓 Pong",
            f"Latencia actual: **`{ms} ms`**\nIntents privilegiados: **`{'Sí' if client.intents_privilegiados else 'No'}`**",
            COLOR_EXITO,
            interaction.guild,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # 3. /anadir-rol-idioma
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

        nombre, bandera = IDIOMAS_DISPONIBLES[idioma.value]
        embed = crear_embed(
            "✅ Rol vinculado",
            f"{rol.mention} ahora está vinculado a **{bandera} {nombre}** (`{idioma.value}`).",
            COLOR_EXITO,
            interaction.guild,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # 4. /veridiomas
    @client.tree.command(
        name="veridiomas",
        description="Muestra los idiomas disponibles y los roles vinculados.",
    )
    async def veridiomas(interaction: discord.Interaction):
        cfg = obtener_guild_cfg(interaction.guild_id)
        lineas = []
        for codigo, (nombre, bandera) in IDIOMAS_DISPONIBLES.items():
            role_ids = cfg["roles_idioma"].get(codigo, [])
            menciones = [
                f"<@&{rid}>"
                for rid in role_ids
                if interaction.guild and interaction.guild.get_role(rid)
            ]
            roles_txt = ", ".join(menciones) if menciones else "*Sin rol*"
            lineas.append(f"{bandera} **{nombre}** (`{codigo}`) → {roles_txt}")

        embed = crear_embed(
            "🌍 Idiomas y Roles",
            "\n".join(lineas),
            COLOR_PRIMARIO,
            interaction.guild,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # 5. /excluir-canal
    @client.tree.command(
        name="excluir-canal",
        description="Excluye o reincorpora uno o varios canales/categorías.",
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
            embed = crear_embed(
                "⚠️ Sin coincidencias",
                f"No encontré ningún canal válido en: `{canales}`.",
                COLOR_AVISO,
                guild,
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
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

        estado = "Excluidos" if excluir else "Reincorporados"
        desc = f"**{estado}:** {', '.join(afectados)}"
        if no_encontrados:
            desc += f"\n**No encontrados:** {', '.join(f'`{x}`' for x in no_encontrados)}"

        embed = crear_embed("🛡️ Exclusiones actualizadas", desc, COLOR_EXITO, guild)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # 6. /ver-excluidos
    @client.tree.command(
        name="ver-excluidos",
        description="Lista los canales y categorías excluidos.",
    )
    async def ver_excluidos(interaction: discord.Interaction):
        cfg = obtener_guild_cfg(interaction.guild_id)
        if not cfg["excluidos"]:
            embed = crear_embed(
                "🛡️ Exclusiones",
                "No hay canales ni categorías excluidos.",
                COLOR_PRIMARIO,
                interaction.guild,
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        items = []
        for cid in cfg["excluidos"]:
            ch = interaction.guild.get_channel(cid) if interaction.guild else None
            items.append(f"• {ch.mention if ch else f'ID `{cid}`'}")

        embed = crear_embed(
            "🛡️ Canales / Categorías Excluidos",
            "\n".join(items),
            COLOR_PRIMARIO,
            interaction.guild,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # 7. /duplicar-canales
    @client.tree.command(
        name="duplicar-canales",
        description="Crea espejos con permisos cruzados, categoría auto/coma y copia historial traducido.",
    )
    @app_commands.describe(
        idioma_base="Idioma principal del servidor (no se duplicará ese idioma)",
        ocultar_origen="Oculta el canal original a los roles de idioma vinculados",
        categorias="Opcional: nombres separados por coma (ej: Información, Comunidad)",
        historial_limite="Cantidad de mensajes previos a traducir por espejo (0 para omitir, máx 100)",
    )
    @app_commands.choices(idioma_base=opciones_idiomas)
    @app_commands.checks.has_permissions(manage_channels=True)
    async def duplicar_canales(
        interaction: discord.Interaction,
        idioma_base: Optional[app_commands.Choice[str]] = None,
        ocultar_origen: bool = True,
        categorias: Optional[str] = None,
        historial_limite: int = 25,
    ):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        cfg = obtener_guild_cfg(guild.id)
        base_code = idioma_base.value if idioma_base else "es"
        limite_hist = max(0, min(historial_limite, 100))

        idiomas_objetivo: Dict[str, List[discord.Role]] = {}
        for lang_code, role_ids in cfg["roles_idioma"].items():
            if lang_code == base_code:
                continue
            roles_validos = [
                guild.get_role(rid)
                for rid in role_ids
                if guild.get_role(rid) is not None
            ]
            if roles_validos:
                idiomas_objetivo[lang_code] = roles_validos

        if not idiomas_objetivo:
            embed = crear_embed(
                "⚠️ Sin roles configurados",
                "Vincula al menos un rol a un idioma distinto al base con `/anadir-rol-idioma`.",
                COLOR_AVISO,
                guild,
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        categoria_respaldo = discord.utils.find(
            lambda c: c.name.strip().lower() in {"información", "informacion"},
            guild.categories,
        )

        categorias_filtradas: List[discord.CategoryChannel] = []
        if categorias and categorias.strip():
            nombres = [n.strip().lower() for n in categorias.split(",") if n.strip()]
            vistos = set()
            for nombre in nombres:
                cat = discord.utils.find(
                    lambda c: c.name.strip().lower() == nombre,
                    guild.categories,
                )
                if cat is None and nombre in {"información", "informacion"}:
                    cat = categoria_respaldo
                if cat is not None and cat.id not in vistos:
                    vistos.add(cat.id)
                    categorias_filtradas.append(cat)

            if not categorias_filtradas:
                embed = crear_embed(
                    "⚠️ Categoría no encontrada",
                    f"No encontré ninguna categoría con ese nombre: **{categorias}**.",
                    COLOR_AVISO,
                    guild,
                )
                await interaction.followup.send(embed=embed, ephemeral=True)
                return

        ids_filtradas = {c.id for c in categorias_filtradas}
        respaldo_filtro = (
            categorias_filtradas[0] if categorias_filtradas else categoria_respaldo
        )

        todos_roles_vinculados = set()
        for rids in cfg["roles_idioma"].values():
            todos_roles_vinculados.update(rids)

        creados = 0
        actualizados = 0
        origenes_ocultos = 0
        fallos_origen = 0
        mensajes_copiados = 0

        for canal in list(guild.text_channels):
            if len(guild.channels) >= 495:
                break
            if canal.id in cfg["espejos_ids"]:
                continue
            if esta_excluido(canal, cfg["excluidos"]):
                continue

            if ids_filtradas:
                categoria_destino = (
                    canal.category
                    if canal.category and canal.category.id in ids_filtradas
                    else respaldo_filtro
                )
            else:
                categoria_destino = canal.category or categoria_respaldo

            origen_id = str(canal.id)
            cfg["espejos"].setdefault(origen_id, {})

            for lang_code, roles in idiomas_objetivo.items():
                if len(guild.channels) >= 495:
                    break

                if ocultar_origen:
                    for r in roles:
                        try:
                            await canal.set_permissions(r, view_channel=False)
                            origenes_ocultos += 1
                        except discord.Forbidden:
                            fallos_origen += 1

                overwrites_espejo = {
                    guild.default_role: discord.PermissionOverwrite(view_channel=False),
                    guild.me: discord.PermissionOverwrite(
                        view_channel=True,
                        send_messages=True,
                        manage_channels=True,
                        manage_permissions=True,
                        manage_webhooks=True,
                    ),
                }

                roles_ids_actuales = {r.id for r in roles}
                for rid in todos_roles_vinculados - roles_ids_actuales:
                    rol_otro = guild.get_role(rid)
                    if rol_otro:
                        overwrites_espejo[rol_otro] = discord.PermissionOverwrite(
                            view_channel=False
                        )

                for r in roles:
                    overwrites_espejo[r] = discord.PermissionOverwrite(
                        view_channel=True,
                        send_messages=False,
                        read_message_history=True,
                    )

                espejo_existente_id = cfg["espejos"][origen_id].get(lang_code)
                espejo_existente = (
                    guild.get_channel(espejo_existente_id)
                    if espejo_existente_id
                    else None
                )

                if isinstance(espejo_existente, discord.TextChannel):
                    try:
                        await espejo_existente.edit(
                            category=categoria_destino,
                            overwrites=overwrites_espejo,
                        )
                        actualizados += 1
                    except discord.Forbidden:
                        pass
                    canal_espejo = espejo_existente
                else:
                    nombre_trad = await traducir_texto(canal.name, lang_code)
                    nombre_base = limpiar_nombre_canal(nombre_trad or canal.name)
                    nombre_final = f"{nombre_base}-{lang_code}"[:100]
                    tema_trad = (
                        await traducir_texto(canal.topic, lang_code)
                        if canal.topic
                        else None
                    )

                    try:
                        canal_espejo = await guild.create_text_channel(
                            name=nombre_final,
                            category=categoria_destino,
                            topic=(tema_trad or canal.topic)[:1024]
                            if (tema_trad or canal.topic)
                            else None,
                            overwrites=overwrites_espejo,
                        )
                    except discord.Forbidden:
                        nombre_cat_err = (
                            categoria_destino.name
                            if categoria_destino
                            else "sin categoría"
                        )
                        embed = crear_embed(
                            "❌ Sin permisos (50013)",
                            f"No pude crear **{nombre_final}** en **{nombre_cat_err}**. "
                            "Sube el rol del bot y activa **Administrar canales**.",
                            COLOR_ERROR,
                            guild,
                        )
                        await interaction.followup.send(embed=embed, ephemeral=True)
                        return

                    cfg["espejos"][origen_id][lang_code] = canal_espejo.id
                    if canal_espejo.id not in cfg["espejos_ids"]:
                        cfg["espejos_ids"].append(canal_espejo.id)
                    creados += 1
                    await asyncio.sleep(0.6)

                # Copiar historial previo traducido vía Webhook
                if limite_hist > 0:
                    clave_hist = str(canal_espejo.id)
                    cfg["mensajes_traducidos"].setdefault(clave_hist, [])
                    ya_enviados = set(cfg["mensajes_traducidos"][clave_hist])

                    try:
                        mensajes_previos = [
                            m
                            async for m in canal.history(
                                limit=limite_hist, oldest_first=True
                            )
                            if not m.author.bot
                            and m.webhook_id is None
                            and m.content
                            and m.content.strip()
                        ]
                    except discord.Forbidden:
                        mensajes_previos = []

                    for m in mensajes_previos:
                        if m.id in ya_enviados:
                            continue
                        try:
                            enviado = await enviar_traduccion_webhook(
                                destino_ch=canal_espejo,
                                autor_nombre=m.author.display_name,
                                avatar_url=m.author.display_avatar.url,
                                texto=m.content,
                                lang_code=lang_code,
                                permitir_fallback_sin_traducir=False,
                            )
                            if enviado:
                                ya_enviados.add(m.id)
                                mensajes_copiados += 1
                                await asyncio.sleep(0.8)
                        except discord.Forbidden:
                            break
                        except Exception as e:
                            print(f"[Historial error {canal.id}->{lang_code}]: {e}")

                    cfg["mensajes_traducidos"][clave_hist] = list(ya_enviados)[-500:]

        actualizar_guild_cfg(guild.id, cfg)
        cats_txt = (
            ", ".join(c.name for c in categorias_filtradas)
            if categorias_filtradas
            else "Auto (categoría del canal)"
        )
        embed = crear_embed(
            "🪞 Duplicación completada",
            f"**Modo categoría:** {cats_txt}\n"
            f"**Espejos creados:** `{creados}` | **Actualizados:** `{actualizados}`\n"
            f"**Historial traducido:** `{mensajes_copiados}` mensajes\n"
            f"**Bloqueos en origen:** `{origenes_ocultos}`"
            + (f" | **Sin permiso:** `{fallos_origen}`" if fallos_origen else ""),
            COLOR_EXITO if fallos_origen == 0 else COLOR_AVISO,
            guild,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    # 8. /eliminar-duplicados
    @client.tree.command(
        name="eliminar-duplicados",
        description="Elimina todos los canales espejo duplicados y limpia su registro.",
    )
    @app_commands.describe(
        restaurar_origen="Quita el bloqueo view_channel de los roles de idioma en canales originales",
        incluir_huerfanos="Borra también canales con sufijo de idioma (-en, -pt, etc.) aunque no estén en JSON",
    )
    @app_commands.checks.has_permissions(manage_channels=True)
    async def eliminar_duplicados(
        interaction: discord.Interaction,
        restaurar_origen: bool = True,
        incluir_huerfanos: bool = True,
    ):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if not guild:
            return

        cfg = obtener_guild_cfg(guild.id)
        ids_espejos_json = set(cfg.get("espejos_ids", []))
        for mapa in cfg.get("espejos", {}).values():
            for cid in mapa.values():
                if isinstance(cid, int):
                    ids_espejos_json.add(cid)

        eliminados = 0
        fallos = 0
        ids_borrados = set()

        for canal in list(guild.text_channels):
            es_registrado = canal.id in ids_espejos_json
            es_huerfano = incluir_huerfanos and any(
                canal.name.endswith(f"-{code}") for code in CODIGOS_IDIOMA
            )
            if not (es_registrado or es_huerfano):
                continue

            try:
                await canal.delete(reason="Limpieza de canales espejo duplicados")
                eliminados += 1
                ids_borrados.add(canal.id)
                await asyncio.sleep(0.6)
            except discord.Forbidden:
                fallos += 1
            except Exception as e:
                print(f"[Error borrando espejo {canal.id}]: {e}")
                fallos += 1

        restaurados = 0
        if restaurar_origen:
            roles_por_id = {r.id: r for r in guild.roles}
            for origen_id in cfg.get("espejos", {}).keys():
                canal_orig = (
                    guild.get_channel(int(origen_id))
                    if origen_id.isdigit()
                    else None
                )
                if not isinstance(canal_orig, discord.TextChannel):
                    continue
                for role_ids in cfg.get("roles_idioma", {}).values():
                    for rid in role_ids:
                        rol = roles_por_id.get(rid)
                        if not rol:
                            continue
                        try:
                            await canal_orig.set_permissions(rol, view_channel=None)
                            restaurados += 1
                        except discord.Forbidden:
                            pass

        cfg["espejos"] = {}
        cfg["espejos_ids"] = []
        for cid in list(cfg.get("mensajes_traducidos", {}).keys()):
            if cid.isdigit() and int(cid) in ids_borrados:
                cfg["mensajes_traducidos"].pop(cid, None)
        actualizar_guild_cfg(guild.id, cfg)

        embed = crear_embed(
            "🧹 Duplicados eliminados",
            f"**Canales borrados:** `{eliminados}`"
            + (f" | **Sin permiso:** `{fallos}`" if fallos else "")
            + (
                f"\n**Permisos restaurados en origen:** `{restaurados}`"
                if restaurar_origen
                else ""
            ),
            COLOR_EXITO if fallos == 0 else COLOR_AVISO,
            guild,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    # 9. /idioma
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
            embed = crear_embed(
                "⚠️ Idioma no definido",
                "Indica `idioma` o asígnate un rol vinculado con `/anadir-rol-idioma`.",
                COLOR_AVISO,
                guild,
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        actualizados = 0
        for canal in list(guild.text_channels):
            if canal.id in cfg["espejos_ids"] or esta_excluido(canal, cfg["excluidos"]):
                continue

            trad_nombre = await traducir_texto(canal.name, destino)
            nuevo_nombre = limpiar_nombre_canal(trad_nombre or canal.name)
            nuevo_tema = (
                await traducir_texto(canal.topic, destino) if canal.topic else None
            )

            try:
                await canal.edit(
                    name=nuevo_nombre[:100],
                    topic=(nuevo_tema or canal.topic)[:1024]
                    if (nuevo_tema or canal.topic)
                    else None,
                )
                actualizados += 1
                await asyncio.sleep(1.2)
            except Exception as e:
                print(f"No se pudo editar {canal.id}: {e}")

        nombre_lang, bandera = IDIOMAS_DISPONIBLES.get(destino, (destino, "🌐"))
        embed = crear_embed(
            "🌍 Canales actualizados",
            f"Idioma: **{bandera} {nombre_lang}**\nCanales editados: **`{actualizados}`**",
            COLOR_EXITO,
            guild,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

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
                "Asigna **Administrar canales** y **Administrar webhooks** al rol del bot y súbelo por encima de los roles de idioma."
            )
        else:
            msg = f"Error ejecutando el comando: `{error}`"

        embed = crear_embed("❌ Error", msg, COLOR_ERROR, interaction.guild)
        try:
            if interaction.response.is_done():
                await interaction.followup.send(embed=embed, ephemeral=True)
            else:
                await interaction.response.send_message(embed=embed, ephemeral=True)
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
