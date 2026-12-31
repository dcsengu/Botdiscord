import asyncio
import json
import os
import re
from pathlib import Path
from aiohttp import web
import discord
from discord import app_commands
from deep_translator import GoogleTranslator

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)

CONFIG_PATH = Path("config_servidor.json")
LOCKS_POR_GUILD: dict[int, asyncio.Lock] = {}

IDIOMAS_DISPONIBLES = {
    "es": "Español",
    "en": "Inglés (English)",
    "pt": "Portugués (Português)",
    "fr": "Francés (Français)",
    "de": "Alemán (Deutsch)",
    "it": "Italiano",
    "ja": "Japonés (日本語)",
    "ru": "Ruso (Русский)",
}

OPCIONES_IDIOMAS = [
    app_commands.Choice(name=nombre, value=codigo)
    for codigo, nombre in IDIOMAS_DISPONIBLES.items()
]


def cargar_config() -> dict:
    if not CONFIG_PATH.exists():
        return {}
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"Error leyendo config: {e}")
        return {}


def guardar_config(data: dict) -> None:
    CONFIG_PATH.write_text(
        json.dumps(data, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def obtener_config_guild(guild_id: int) -> dict:
    data = cargar_config()
    key = str(guild_id)
    if key not in data:
        data[key] = {
            "excluidos": [],
            "roles": {},       # {role_id_str: codigo_idioma}
            "espejos": {},     # {canal_origen_id_str: {codigo_idioma: canal_espejo_id}}
            "idioma_actual": None,
        }
        guardar_config(data)
    cfg = data[key]
    cfg.setdefault("excluidos", [])
    cfg.setdefault("roles", {})
    cfg.setdefault("espejos", {})
    cfg.setdefault("idioma_actual", None)
    return cfg


def obtener_lock(guild_id: int) -> asyncio.Lock:
    if guild_id not in LOCKS_POR_GUILD:
        LOCKS_POR_GUILD[guild_id] = asyncio.Lock()
    return LOCKS_POR_GUILD[guild_id]


def formatear_nombre_canal(texto: str, es_categoria_o_voz: bool = False) -> str:
    if es_categoria_o_voz:
        return texto[:100]
    limpio = texto.lower().strip()
    limpio = re.sub(r"\s+", "-", limpio)
    limpio = re.sub(r"[^a-z0-9\-_áéíóúñü]", "", limpio)
    return limpio[:95] if limpio else "canal"


def traducir_texto(texto: str, idioma_destino: str) -> str:
    if not texto or not texto.strip():
        return texto
    try:
        return GoogleTranslator(source="auto", target=idioma_destino).translate(texto)
    except Exception as e:
        print(f"Error traduciendo '{texto}': {e}")
        return texto


async def asegurar_espejos_canal(
    guild: discord.Guild,
    origen: discord.TextChannel,
    roles_por_idioma: dict[str, discord.Role],
    idioma_origen: str = "es",
) -> dict[str, int]:
    """Crea o reutiliza canales espejo usando SOLO los roles vinculados por el usuario."""
    data = cargar_config()
    cfg = data.setdefault(
        str(guild.id),
        {"excluidos": [], "roles": {}, "espejos": {}, "idioma_actual": None},
    )
    espejos_guild = cfg.setdefault("espejos", {})
    mapa_canal = espejos_guild.setdefault(str(origen.id), {})

    for codigo, rol_objetivo in roles_por_idioma.items():
        if codigo == idioma_origen:
            continue

        canal_existente_id = mapa_canal.get(codigo)
        if canal_existente_id and guild.get_channel(canal_existente_id):
            continue

        base_traducida = await asyncio.to_thread(traducir_texto, origen.name, codigo)
        nombre_espejo = formatear_nombre_canal(f"{base_traducida}-{codigo}")

        overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            rol_objetivo: discord.PermissionOverwrite(
                view_channel=True,
                read_message_history=True,
                send_messages=False,
            ),
        }

        for otro_cod, otro_rol in roles_por_idioma.items():
            if otro_cod != codigo and otro_rol.id != rol_objetivo.id:
                overwrites[otro_rol] = discord.PermissionOverwrite(view_channel=False)

        if guild.me:
            overwrites[guild.me] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                manage_channels=True,
            )

        nuevo_canal = await guild.create_text_channel(
            name=nombre_espejo,
            category=origen.category,
            topic=f"Espejo automático ({codigo}) de #{origen.name}",
            overwrites=overwrites,
            reason=f"Espejo de idioma {codigo} para {origen.name}",
        )
        mapa_canal[codigo] = nuevo_canal.id
        await asyncio.sleep(1.2)

    guardar_config(data)
    return mapa_canal


async def traducir_canales_guild(guild: discord.Guild, codigo_idioma: str) -> tuple[int, int]:
    """Traduce nombres y temas de canales no excluidos de forma global."""
    lock = obtener_lock(guild.id)
    async with lock:
        cfg = obtener_config_guild(guild.id)
        excluidos = set(cfg.get("excluidos", []))
        ids_espejos = {
            cid
            for mapa in cfg.get("espejos", {}).values()
            for cid in mapa.values()
        }

        actualizados = 0
        omitidos = 0

        for channel in guild.channels:
            if channel.id in excluidos or channel.id in ids_espejos:
                omitidos += 1
                continue

            try:
                es_cat_o_voz = isinstance(
                    channel,
                    (discord.CategoryChannel, discord.VoiceChannel, discord.StageChannel),
                )
                nombre_traducido = await asyncio.to_thread(
                    traducir_texto, channel.name, codigo_idioma
                )
                nuevo_nombre = formatear_nombre_canal(nombre_traducido, es_cat_o_voz)

                if isinstance(channel, (discord.TextChannel, discord.ForumChannel)) and channel.topic:
                    nuevo_topic = await asyncio.to_thread(
                        traducir_texto, channel.topic, codigo_idioma
                    )
                    await channel.edit(name=nuevo_nombre, topic=nuevo_topic[:1024])
                else:
                    await channel.edit(name=nuevo_nombre)

                actualizados += 1
                await asyncio.sleep(1.5)
            except discord.Forbidden:
                print(f"Sin permisos para editar: {channel.name}")
            except Exception as e:
                print(f"Error editando {channel.name}: {e}")

        data = cargar_config()
        data.setdefault(
            str(guild.id),
            {"excluidos": [], "roles": {}, "espejos": {}, "idioma_actual": None},
        )["idioma_actual"] = codigo_idioma
        guardar_config(data)

        return actualizados, omitidos


@tree.command(name="ping", description="Responde pong")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message("pong")


@tree.command(
    name="excluir-canal",
    description="Activa o desactiva la traducción/duplicación para un canal",
)
@app_commands.describe(
    canal="Canal o categoría a excluir o incluir",
    excluir="True = no tocar | False = permitir",
)
@app_commands.checks.has_permissions(manage_channels=True)
async def excluir_canal(
    interaction: discord.Interaction,
    canal: discord.abc.GuildChannel,
    excluir: bool = True,
):
    if not interaction.guild:
        await interaction.response.send_message("Solo funciona en servidores.", ephemeral=True)
        return

    data = cargar_config()
    cfg = data.setdefault(
        str(interaction.guild.id),
        {"excluidos": [], "roles": {}, "espejos": {}, "idioma_actual": None},
    )
    excluidos = set(cfg.get("excluidos", []))

    if excluir:
        excluidos.add(canal.id)
        msg = f"🚫 {canal.mention} excluido."
    else:
        excluidos.discard(canal.id)
        msg = f"✅ {canal.mention} incluido."

    cfg["excluidos"] = list(excluidos)
    guardar_config(data)
    await interaction.response.send_message(msg, ephemeral=True)


@tree.command(name="ver-excluidos", description="Muestra los canales excluidos")
async def ver_excluidos(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message("Solo funciona en servidores.", ephemeral=True)
        return

    cfg = obtener_config_guild(interaction.guild.id)
    ids = cfg.get("excluidos", [])
    if not ids:
        await interaction.response.send_message("No hay canales excluidos.", ephemeral=True)
        return

    lineas = [
        f"• {interaction.guild.get_channel(i).mention if interaction.guild.get_channel(i) else i}"
        for i in ids
    ]
    await interaction.response.send_message("🚫 **Excluidos:**\n" + "\n".join(lineas), ephemeral=True)


@tree.command(name="veridiomas", description="Muestra idiomas disponibles y roles vinculados")
async def veridiomas(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message("Solo funciona en servidores.", ephemeral=True)
        return

    cfg = obtener_config_guild(interaction.guild.id)
    roles_cfg = cfg.get("roles", {})
    agrupado = {c: [] for c in IDIOMAS_DISPONIBLES}

    for rid, cod in roles_cfg.items():
        rol = interaction.guild.get_role(int(rid))
        if rol and cod in agrupado:
            agrupado[cod].append(rol.mention)

    lineas = [
        f"• **{n}** (`{c}`): {', '.join(agrupado[c]) or '*sin rol*'}"
        for c, n in IDIOMAS_DISPONIBLES.items()
    ]
    await interaction.response.send_message("🌐 **Idiomas:**\n" + "\n".join(lineas), ephemeral=True)


@tree.command(
    name="anadir-rol-idioma",
    description="Vincula un rol ya creado en el servidor a un idioma",
)
@app_commands.describe(rol="Rol del servidor", idioma="Idioma del rol")
@app_commands.choices(idioma=OPCIONES_IDIOMAS)
@app_commands.checks.has_permissions(manage_roles=True)
async def anadir_rol_idioma(
    interaction: discord.Interaction,
    rol: discord.Role,
    idioma: app_commands.Choice[str],
):
    if not interaction.guild:
        await interaction.response.send_message("Solo funciona en servidores.", ephemeral=True)
        return

    data = cargar_config()
    cfg = data.setdefault(
        str(interaction.guild.id),
        {"excluidos": [], "roles": {}, "espejos": {}, "idioma_actual": None},
    )
    cfg.setdefault("roles", {})[str(rol.id)] = idioma.value
    guardar_config(data)

    await interaction.response.send_message(
        f"✅ {rol.mention} vinculado a **{idioma.name}** (`{idioma.value}`).",
        ephemeral=True,
    )


@tree.command(
    name="duplicar-canales",
    description="Crea canales espejo solo para los roles de idioma que ya vinculaste",
)
@app_commands.describe(idioma_base="Idioma original de tus canales (por defecto Español)")
@app_commands.choices(idioma_base=OPCIONES_IDIOMAS)
@app_commands.checks.has_permissions(manage_channels=True)
async def duplicar_canales(
    interaction: discord.Interaction,
    idioma_base: app_commands.Choice[str] | None = None,
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    if not guild:
        await interaction.followup.send("Solo funciona en servidores.")
        return

    cfg = obtener_config_guild(guild.id)
    excluidos = set(cfg.get("excluidos", []))
    roles_cfg = cfg.get("roles", {})

    roles_por_idioma: dict[str, discord.Role] = {}
    for role_id_str, cod in roles_cfg.items():
        rol = guild.get_role(int(role_id_str))
        if rol and cod in IDIOMAS_DISPONIBLES and cod not in roles_por_idioma:
            roles_por_idioma[cod] = rol

    if not roles_por_idioma:
        await interaction.followup.send(
            "❌ No hay roles vinculados. Crea tus roles y usa `/anadir-rol-idioma` primero."
        )
        return

    cod_base = idioma_base.value if idioma_base else "es"
    creados = 0

    for canal in guild.text_channels:
        if canal.id in excluidos:
            continue
        es_espejo = any(canal.id in mapa.values() for mapa in cfg.get("espejos", {}).values())
        if es_espejo:
            continue

        antes = set(
            obtener_config_guild(guild.id).get("espejos", {}).get(str(canal.id), {}).values()
        )
        despues_mapa = await asegurar_espejos_canal(guild, canal, roles_por_idioma, cod_base)
        creados += max(0, len(set(despues_mapa.values()) - antes))

    await interaction.followup.send(
        f"✅ Listo. Se crearon **{creados}** canales espejo usando tus **{len(roles_por_idioma)}** roles vinculados."
    )


@tree.command(
    name="idioma",
    description="Traduce nombres/temas de canales no excluidos al idioma elegido o al de tu rol",
)
@app_commands.describe(idioma="Opcional: idioma destino")
@app_commands.choices(idioma=OPCIONES_IDIOMAS)
@app_commands.checks.has_permissions(manage_channels=True)
async def cambiar_idioma(
    interaction: discord.Interaction,
    idioma: app_commands.Choice[str] | None = None,
):
    await interaction.response.defer(ephemeral=True)
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        await interaction.followup.send("Solo funciona en servidores.")
        return

    cfg = obtener_config_guild(interaction.guild.id)
    codigo = idioma.value if idioma else None

    if not codigo:
        roles_cfg = cfg.get("roles", {})
        for rol in interaction.user.roles:
            if roles_cfg.get(str(rol.id)) in IDIOMAS_DISPONIBLES:
                codigo = roles_cfg[str(rol.id)]
                break

    if not codigo:
        await interaction.followup.send("❌ Elige un idioma o vincula tu rol con `/anadir-rol-idioma`.")
        return

    actualizados, omitidos = await traducir_canales_guild(interaction.guild, codigo)
    await interaction.followup.send(
        f"✅ Idioma: **{IDIOMAS_DISPONIBLES[codigo]}** | Traducidos: **{actualizados}** | Excluidos: **{omitidos}**."
    )


@cambiar_idioma.error
@excluir_canal.error
@anadir_rol_idioma.error
@duplicar_canales.error
async def error_permisos(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        await interaction.response.send_message("❌ No tienes permisos suficientes.", ephemeral=True)


@client.event
async def on_message(message: discord.Message):
    if not message.guild or message.author.bot or message.webhook_id is not None:
        return
    if not isinstance(message.channel, discord.TextChannel):
        return

    cfg = obtener_config_guild(message.guild.id)
    if message.channel.id in set(cfg.get("excluidos", [])):
        return

    mapa_espejos = cfg.get("espejos", {}).get(str(message.channel.id))
    if not mapa_espejos:
        return

    contenido = message.content.strip()
    if not contenido:
        return

    for codigo, canal_id in mapa_espejos.items():
        destino = message.guild.get_channel(canal_id)
        if not isinstance(destino, discord.TextChannel):
            continue

        traducido = await asyncio.to_thread(traducir_texto, contenido, codigo)
        try:
            await destino.send(
                f"**{message.author.display_name}** ({codigo}):\n{traducido}",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            await asyncio.sleep(0.6)
        except Exception as e:
            print(f"Error enviando espejo a #{destino.name}: {e}")


@client.event
async def on_ready():
    await tree.sync()
    print(f"Conectado como {client.user}")


async def health_handler(request: web.Request) -> web.Response:
    return web.Response(text="ok", status=200)


async def start_health_server() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/", health_handler)
    app.router.add_get("/health", health_handler)

    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", "10000"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"Servidor HTTP escuchando en 0.0.0.0:{port}")
    return runner


async def main() -> None:
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        raise RuntimeError("Falta configurar DISCORD_TOKEN en Environment Variables")

    runner = await start_health_server()
    try:
        await client.start(token)
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
