import asyncio
import json
import os
import re
import traceback
import unicodedata
from typing import Dict, List, Optional, Tuple

import discord
from aiohttp import web
from deep_translator import GoogleTranslator
from discord import app_commands

# ==========================================
# CONFIGURACIÓN
# ==========================================
ARCHIVO_CONFIG = "config_servidor.json"
IDIOMA_BASE = "es"

IDIOMAS_DISPONIBLES: Dict[str, str] = {
    "es": "Español",
    "en": "Inglés",
    "pt": "Portugués",
    "fr": "Francés",
    "de": "Alemán",
    "it": "Italiano",
    "ja": "Japonés",
    "ru": "Ruso",
}

CODIGOS_ESPEJO = tuple(c for c in IDIOMAS_DISPONIBLES if c != IDIOMA_BASE)

COLOR_PRINCIPAL = 0x2B2D31
COLOR_OK = 0x23A55A
COLOR_AVISO = 0xEAB308
COLOR_ERROR = 0xEF4444


def embed_ui(
    titulo: str,
    texto: str = "",
    color: int = COLOR_PRINCIPAL,
    guild: Optional[discord.Guild] = None,
) -> discord.Embed:
    emb = discord.Embed(title=titulo, description=texto, color=color)
    if guild and guild.icon:
        emb.set_thumbnail(url=guild.icon.url)
    return emb


def normalizar_texto(texto: str) -> str:
    sin_tildes = "".join(
        c
        for c in unicodedata.normalize("NFD", texto.strip().lower())
        if unicodedata.category(c) != "Mn"
    )
    return re.sub(r"\s+", " ", sin_tildes)


def buscar_categoria(
    guild: discord.Guild, nombre_entrada: str
) -> Optional[discord.CategoryChannel]:
    objetivo = normalizar_texto(nombre_entrada)
    if not objetivo:
        return None

    for cat in guild.categories:
        if normalizar_texto(cat.name) == objetivo:
            return cat

    for cat in guild.categories:
        norm_cat = normalizar_texto(cat.name)
        if objetivo in norm_cat or norm_cat in objetivo:
            return cat
        if len(objetivo) >= 5 and len(norm_cat) >= 5:
            coincidencias = sum(1 for a, b in zip(objetivo, norm_cat) if a == b)
            if coincidencias >= max(len(objetivo), len(norm_cat)) - 2:
                return cat

    return None


# ==========================================
# CONFIG POR SERVIDOR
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
            "mensajes_enlazados": {},
            "auto_duplicar": False,
            "categorias_vigiladas": [],
        }
        guardar_config(data)
    else:
        data[gid].setdefault("roles_idioma", {})
        data[gid].setdefault("excluidos", [])
        data[gid].setdefault("espejos", {})
        data[gid].setdefault("espejos_ids", [])
        data[gid].setdefault("mensajes_traducidos", {})
        data[gid].setdefault("mensajes_enlazados", {})
        data[gid].setdefault("auto_duplicar", False)
        data[gid].setdefault("categorias_vigiladas", [])
    return data[gid]


def actualizar_guild_cfg(guild_id: int, guild_cfg: dict) -> None:
    data = cargar_config()
    data[str(guild_id)] = guild_cfg
    guardar_config(data)


# ==========================================
# TRADUCCIÓN, WEBHOOKS Y CANALES
# ==========================================
def traducir_texto_sync(
    texto: str, destino: str, origen: str = IDIOMA_BASE
) -> Optional[str]:
    if not texto or not texto.strip():
        return None
    try:
        traducido = GoogleTranslator(source=origen, target=destino).translate(texto)
        if traducido and traducido.strip():
            return traducido.strip()
        # Segundo intento con auto si con origen fijo devolvió vacío
        traducido_auto = GoogleTranslator(source="auto", target=destino).translate(texto)
        return traducido_auto.strip() if traducido_auto else None
    except Exception as e:
        print(f"[traducir {origen}->{destino}]: {e}")
        return None


async def traducir_texto(
    texto: str, destino: str, origen: str = IDIOMA_BASE
) -> Optional[str]:
    return await asyncio.to_thread(traducir_texto_sync, texto, destino, origen)


async def obtener_o_crear_webhook(canal: discord.TextChannel) -> Optional[discord.Webhook]:
    try:
        webhooks = await canal.webhooks()
        propio = discord.utils.get(webhooks, name="Relay")
        if propio:
            return propio
        return await canal.create_webhook(name="Relay")
    except discord.Forbidden:
        return None
    except Exception as e:
        print(f"[webhook {canal.id}]: {e}")
        return None


async def enviar_traduccion_webhook(
    destino_ch: discord.TextChannel,
    autor_nombre: str,
    avatar_url: str,
    texto: str,
    lang_code: str,
    *,
    adjuntos_urls: Optional[List[str]] = None,
    permitir_fallback_sin_traducir: bool = True,
) -> Optional[int]:
    """Envía el mensaje traducido y devuelve el ID del mensaje creado en el espejo."""
    contenido_final = ""
    if texto and texto.strip():
        texto_traducido = await traducir_texto(texto, lang_code, origen=IDIOMA_BASE)
        if not texto_traducido:
            if not permitir_fallback_sin_traducir:
                return None
            texto_traducido = texto
        contenido_final = texto_traducido

    if adjuntos_urls:
        bloque_urls = "\n".join(adjuntos_urls)
        contenido_final = (
            f"{contenido_final}\n{bloque_urls}".strip()
            if contenido_final
            else bloque_urls
        )

    if not contenido_final:
        return None

    contenido = contenido_final[:2000]
    webhook = await obtener_o_crear_webhook(destino_ch)

    if webhook:
        msg_enviado = await webhook.send(
            content=contenido,
            username=autor_nombre[:80],
            avatar_url=avatar_url,
            wait=True,
        )
        return msg_enviado.id if msg_enviado else None
    else:
        msg_enviado = await destino_ch.send(f"**{autor_nombre}:** {contenido}")
        return msg_enviado.id


def limpiar_nombre_canal(nombre: str) -> str:
    limpio = nombre.strip().lower().replace(" ", "-")
    permitidos = "".join(c for c in limpio if c.isalnum() or c in "-_")
    return permitidos[:95] if permitidos else "canal"


def es_canal_espejo_por_nombre(nombre: str) -> Optional[str]:
    for code in CODIGOS_ESPEJO:
        if nombre.endswith(f"-{code}"):
            return code
    return None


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


async def obtener_categoria_con_espacio(
    guild: discord.Guild,
    preferida: Optional[discord.CategoryChannel],
    creadas_extra: Dict[int, List[discord.CategoryChannel]],
) -> Optional[discord.CategoryChannel]:
    if preferida is not None and len(preferida.channels) < 50:
        return preferida

    base_id = preferida.id if preferida else 0
    base_nombre = preferida.name if preferida else "Espejos"

    extras = creadas_extra.setdefault(base_id, [])
    for cat in extras:
        if len(cat.channels) < 50:
            return cat

    prefijo = f"{base_nombre.lower()}-"
    for cat in guild.categories:
        if cat.name.lower().startswith(prefijo) and len(cat.channels) < 50:
            extras.append(cat)
            return cat

    if len(guild.channels) >= 495:
        return None

    indice = len(extras) + 2
    nombre_nueva = f"{base_nombre}-{indice}"[:100]
    try:
        nueva_cat = await guild.create_category(
            name=nombre_nueva,
            overwrites=preferida.overwrites if preferida else None,
            reason="Continuación por límite de 50 canales",
        )
        extras.append(nueva_cat)
        return nueva_cat
    except discord.Forbidden:
        return None


async def redescubrir_espejos_de_canal(
    guild: discord.Guild, canal: discord.TextChannel, cfg: dict
) -> Dict[str, int]:
    """
    Si Render reinició y vació config_servidor.json, reconstruye los canales espejo
    de un canal base (ej: #anuncios -> #announcements-en, #anuncios-pt, etc.).
    """
    encontrados: Dict[str, int] = {}
    nombre_orig_norm = normalizar_texto(canal.name)
    cat_orig_norm = normalizar_texto(canal.category.name) if canal.category else None

    nombres_esperados: Dict[str, str] = {}
    for code in CODIGOS_ESPEJO:
        trad = await traducir_texto(canal.name, code, origen=IDIOMA_BASE)
        base = limpiar_nombre_canal(trad or canal.name)
        nombres_esperados[code] = f"{base}-{code}"

    candidatos_misma_cat: List[discord.TextChannel] = []
    candidatos_guild: List[discord.TextChannel] = []

    for ch in guild.text_channels:
        if ch.id == canal.id:
            continue
        code = es_canal_espejo_por_nombre(ch.name)
        if not code:
            continue
        candidatos_guild.append(ch)
        if cat_orig_norm and ch.category:
            cat_ch_norm = normalizar_texto(ch.category.name)
            if cat_ch_norm == cat_orig_norm or cat_ch_norm.startswith(f"{cat_orig_norm}-"):
                candidatos_misma_cat.append(ch)
        elif cat_orig_norm is None and ch.category is None:
            candidatos_misma_cat.append(ch)

    for pool in (candidatos_misma_cat, candidatos_guild):
        for ch in pool:
            code = es_canal_espejo_por_nombre(ch.name)
            if not code or code in encontrados:
                continue
            ch_norm = normalizar_texto(ch.name)
            esperado_norm = normalizar_texto(nombres_esperados.get(code, ""))
            if ch_norm == esperado_norm or ch_norm == f"{nombre_orig_norm}-{code}":
                encontrados[code] = ch.id

    if encontrados:
        cfg["espejos"][str(canal.id)] = encontrados
        for cid in encontrados.values():
            if cid not in cfg["espejos_ids"]:
                cfg["espejos_ids"].append(cid)
        actualizar_guild_cfg(guild.id, cfg)

    return encontrados


async def crear_o_actualizar_espejos_de_canal(
    guild: discord.Guild,
    canal: discord.TextChannel,
    cfg: dict,
    idiomas_objetivo: Dict[str, List[discord.Role]],
    roles_espanol: List[discord.Role],
    todos_roles_vinculados: set,
    categorias_extra: Dict[int, List[discord.CategoryChannel]],
    ocultar_origen: bool = True,
    historial_limite: int = 25,
) -> Tuple[int, int, int, int, int]:
    """Crea o sincroniza los espejos de un único canal base."""
    creados = 0
    actualizados = 0
    origenes_ocultos = 0
    fallos_origen = 0
    mensajes_copiados = 0

    ids_roles_espanol = {r.id for r in roles_espanol}

    for r_es in roles_espanol:
        try:
            await canal.set_permissions(r_es, view_channel=True)
        except discord.Forbidden:
            pass

    origen_id = str(canal.id)
    cfg["espejos"].setdefault(origen_id, {})
    cat_base = canal.category

    for lang_code, roles in idiomas_objetivo.items():
        if len(guild.channels) >= 495:
            break

        categoria_destino = await obtener_categoria_con_espacio(
            guild, cat_base, categorias_extra
        )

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
                manage_messages=True,
            ),
        }

        roles_ids_actuales = {r.id for r in roles}
        for rid in (todos_roles_vinculados | ids_roles_espanol) - roles_ids_actuales:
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
            guild.get_channel(espejo_existente_id) if espejo_existente_id else None
        )

        if isinstance(espejo_existente, discord.TextChannel):
            try:
                await espejo_existente.edit(
                    category=categoria_destino,
                    overwrites=overwrites_espejo,
                )
                actualizados += 1
            except discord.HTTPException:
                pass
            canal_espejo = espejo_existente
        else:
            nombre_trad = await traducir_texto(canal.name, lang_code, origen=IDIOMA_BASE)
            nombre_base = limpiar_nombre_canal(nombre_trad or canal.name)
            nombre_final = f"{nombre_base}-{lang_code}"[:100]
            tema_trad = (
                await traducir_texto(canal.topic, lang_code, origen=IDIOMA_BASE)
                if canal.topic
                else None
            )
            tema_final = tema_trad or canal.topic

            try:
                canal_espejo = await guild.create_text_channel(
                    name=nombre_final,
                    category=categoria_destino,
                    topic=tema_final[:1024] if tema_final else None,
                    overwrites=overwrites_espejo,
                )
            except discord.HTTPException as e:
                if e.code == 50035:
                    canal_espejo = await guild.create_text_channel(
                        name=nombre_final,
                        category=None,
                        topic=tema_final[:1024] if tema_final else None,
                        overwrites=overwrites_espejo,
                    )
                else:
                    raise

            cfg["espejos"][origen_id][lang_code] = canal_espejo.id
            if canal_espejo.id not in cfg["espejos_ids"]:
                cfg["espejos_ids"].append(canal_espejo.id)
            creados += 1
            await asyncio.sleep(0.5)

        if historial_limite > 0:
            clave_hist = str(canal_espejo.id)
            cfg["mensajes_traducidos"].setdefault(clave_hist, [])
            ya_enviados = set(cfg["mensajes_traducidos"][clave_hist])

            try:
                mensajes_previos = [
                    m
                    async for m in canal.history(
                        limit=historial_limite, oldest_first=True
                    )
                    if not m.author.bot
                    and m.webhook_id is None
                    and ((m.content and m.content.strip()) or m.attachments)
                ]
            except discord.Forbidden:
                mensajes_previos = []

            for m in mensajes_previos:
                if m.id in ya_enviados:
                    continue
                try:
                    adj_urls = [a.url for a in m.attachments]
                    msg_espejo_id = await enviar_traduccion_webhook(
                        destino_ch=canal_espejo,
                        autor_nombre=m.author.display_name,
                        avatar_url=m.author.display_avatar.url,
                        texto=m.content or "",
                        lang_code=lang_code,
                        adjuntos_urls=adj_urls,
                        permitir_fallback_sin_traducir=True,
                    )
                    if msg_espejo_id:
                        ya_enviados.add(m.id)
                        enlaces = cfg["mensajes_enlazados"].setdefault(str(m.id), [])
                        enlaces.append({"ch": canal_espejo.id, "msg": msg_espejo_id})
                        mensajes_copiados += 1
                        await asyncio.sleep(0.7)
                except discord.Forbidden:
                    break
                except Exception as e:
                    print(f"[hist {canal.id}->{lang_code}]: {e}")

            cfg["mensajes_traducidos"][clave_hist] = list(ya_enviados)[-500:]

    return creados, actualizados, origenes_ocultos, fallos_origen, mensajes_copiados


async def borrar_mensajes_enlazados(guild: discord.Guild, message_id: int) -> None:
    """Borra en todos los canales espejo las copias asociadas a un mensaje eliminado."""
    cfg = obtener_guild_cfg(guild.id)
    mid_str = str(message_id)
    enlaces = cfg.get("mensajes_enlazados", {}).pop(mid_str, None)

    if enlaces:
        for item in enlaces:
            ch = guild.get_channel(int(item["ch"]))
            if isinstance(ch, discord.TextChannel):
                try:
                    partial = ch.get_partial_message(int(item["msg"]))
                    await partial.delete()
                except (discord.NotFound, discord.Forbidden):
                    pass
                except Exception as e:
                    print(f"[borrar espejo msg]: {e}")

    # También limpiar si el mensaje borrado era uno de los espejos
    for orig_id, lista in list(cfg.get("mensajes_enlazados", {}).items()):
        filtrada = [it for it in lista if int(it["msg"]) != message_id]
        if len(filtrada) != len(lista):
            if filtrada:
                cfg["mensajes_enlazados"][orig_id] = filtrada
            else:
                cfg["mensajes_enlazados"].pop(orig_id, None)

    actualizar_guild_cfg(guild.id, cfg)


# ==========================================
# CLIENTE
# ==========================================
class Bot(discord.Client):
    def __init__(self, *, con_intents_privilegiados: bool = True):
        intents = discord.Intents.default()
        if con_intents_privilegiados:
            intents.message_content = True
            intents.members = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.intents_privilegiados = con_intents_privilegiados
        self._registrado = False
        self._canales_en_proceso = set()

    async def sync_guild(self, guild: discord.Guild) -> None:
        try:
            self.tree.clear_commands(guild=guild)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            print(f"sync {guild.name}: {len(synced)} comandos")
        except Exception as e:
            print(f"error sync {guild.id}: {e}")

    async def on_ready(self):
        print(f"online: {self.user} ({self.user.id})")
        if not self.intents_privilegiados:
            print("sin intents privilegiados; revisa el developer portal")

        try:
            await self.http.bulk_upsert_global_commands(self.application_id, [])
        except Exception as e:
            print(f"limpiar globales: {e}")

        for guild in self.guilds:
            await self.sync_guild(guild)

    async def on_guild_join(self, guild: discord.Guild):
        await self.sync_guild(guild)

    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel):
        """Si /duplicando está activo, duplica automáticamente cualquier canal nuevo creado en las categorías vigiladas."""
        if not isinstance(channel, discord.TextChannel):
            return
        if channel.id in self._canales_en_proceso:
            return
        if es_canal_espejo_por_nombre(channel.name):
            return

        guild = channel.guild
        cfg = obtener_guild_cfg(guild.id)

        if not cfg.get("auto_duplicar", False):
            return
        if channel.id in cfg["espejos_ids"]:
            return
        if esta_excluido(channel, cfg["excluidos"]):
            return

        cats_vigiladas = cfg.get("categorias_vigiladas", [])
        if cats_vigiladas:
            if not channel.category or channel.category.id not in cats_vigiladas:
                return

        roles_espanol = [
            guild.get_role(rid)
            for rid in cfg["roles_idioma"].get(IDIOMA_BASE, [])
            if guild.get_role(rid) is not None
        ]
        ids_roles_espanol = {r.id for r in roles_espanol}

        idiomas_objetivo: Dict[str, List[discord.Role]] = {}
        for lang_code, role_ids in cfg["roles_idioma"].items():
            if lang_code == IDIOMA_BASE:
                continue
            roles_validos = [
                guild.get_role(rid)
                for rid in role_ids
                if guild.get_role(rid) is not None and rid not in ids_roles_espanol
            ]
            if roles_validos:
                idiomas_objetivo[lang_code] = roles_validos

        if not idiomas_objetivo:
            return

        todos_roles_vinculados = set()
        for rids in cfg["roles_idioma"].values():
            todos_roles_vinculados.update(rids)

        self._canales_en_proceso.add(channel.id)
        try:
            await asyncio.sleep(1.5)
            categorias_extra: Dict[int, List[discord.CategoryChannel]] = {}
            await crear_o_actualizar_espejos_de_canal(
                guild=guild,
                canal=channel,
                cfg=cfg,
                idiomas_objetivo=idiomas_objetivo,
                roles_espanol=roles_espanol,
                todos_roles_vinculados=todos_roles_vinculados,
                categorias_extra=categorias_extra,
                ocultar_origen=True,
                historial_limite=0,
            )
            actualizar_guild_cfg(guild.id, cfg)
            print(f"[auto-duplicar] espejos creados para #{channel.name}")
        except Exception as e:
            print(f"[auto-duplicar error #{channel.name}]: {e}")
        finally:
            self._canales_en_proceso.discard(channel.id)

    async def on_message_delete(self, message: discord.Message):
        if not message.guild:
            return
        await borrar_mensajes_enlazados(message.guild, message.id)

    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        if not payload.guild_id:
            return
        guild = self.get_guild(payload.guild_id)
        if guild:
            await borrar_mensajes_enlazados(guild, payload.message_id)

    async def on_raw_bulk_message_delete(
        self, payload: discord.RawBulkMessageDeleteEvent
    ):
        if not payload.guild_id:
            return
        guild = self.get_guild(payload.guild_id)
        if not guild:
            return
        for mid in payload.message_ids:
            await borrar_mensajes_enlazados(guild, mid)

    async def on_message(self, message: discord.Message):
        if message.author.bot or message.webhook_id is not None or not message.guild:
            return
        if not isinstance(message.channel, discord.TextChannel):
            return

        tiene_texto = bool(message.content and message.content.strip())
        tiene_adjuntos = bool(message.attachments)
        if not tiene_texto and not tiene_adjuntos:
            if not self.intents_privilegiados:
                print("[relay] message.content vacío: activa Message Content Intent")
            return

        if es_canal_espejo_por_nombre(message.channel.name):
            return

        cfg = obtener_guild_cfg(message.guild.id)

        if message.channel.id in cfg["espejos_ids"]:
            return
        if esta_excluido(message.channel, cfg["excluidos"]):
            return

        origen_id = str(message.channel.id)
        espejos_canal: Dict[str, int] = dict(cfg["espejos"].get(origen_id, {}))

        if not espejos_canal:
            espejos_canal = await redescubrir_espejos_de_canal(
                message.guild, message.channel, cfg
            )

        if not espejos_canal:
            return

        avatar_url = message.author.display_avatar.url
        autor_nombre = message.author.display_name
        adj_urls = [a.url for a in message.attachments]
        hubo_cambios = False
        enlaces_msg: List[Dict[str, int]] = []

        for lang_code, espejo_channel_id in list(espejos_canal.items()):
            if lang_code == IDIOMA_BASE:
                continue

            destino_ch = message.guild.get_channel(int(espejo_channel_id))
            if not isinstance(destino_ch, discord.TextChannel):
                espejos_canal.pop(lang_code, None)
                hubo_cambios = True
                continue

            try:
                msg_espejo_id = await enviar_traduccion_webhook(
                    destino_ch=destino_ch,
                    autor_nombre=autor_nombre,
                    avatar_url=avatar_url,
                    texto=message.content or "",
                    lang_code=lang_code,
                    adjuntos_urls=adj_urls,
                    permitir_fallback_sin_traducir=True,
                )
                if msg_espejo_id:
                    enlaces_msg.append({"ch": destino_ch.id, "msg": msg_espejo_id})
            except discord.Forbidden:
                print(f"[relay] sin permiso en {destino_ch.id}")
            except Exception as e:
                print(f"[relay] error envio {destino_ch.id}: {e}")

        if hubo_cambios:
            cfg["espejos"][origen_id] = espejos_canal
            if not espejos_canal:
                nuevos = await redescubrir_espejos_de_canal(
                    message.guild, message.channel, cfg
                )
                for lang_code, ch_id in nuevos.items():
                    destino_ch = message.guild.get_channel(ch_id)
                    if isinstance(destino_ch, discord.TextChannel):
                        try:
                            msg_espejo_id = await enviar_traduccion_webhook(
                                destino_ch=destino_ch,
                                autor_nombre=autor_nombre,
                                avatar_url=avatar_url,
                                texto=message.content or "",
                                lang_code=lang_code,
                                adjuntos_urls=adj_urls,
                                permitir_fallback_sin_traducir=True,
                            )
                            if msg_espejo_id:
                                enlaces_msg.append(
                                    {"ch": destino_ch.id, "msg": msg_espejo_id}
                                )
                        except Exception:
                            pass

        if enlaces_msg:
            cfg["mensajes_enlazados"][str(message.id)] = enlaces_msg
            # Mantener máximo 2000 registros recientes para no inflar el JSON
            if len(cfg["mensajes_enlazados"]) > 2000:
                claves_viejas = list(cfg["mensajes_enlazados"].keys())[:-2000]
                for k in claves_viejas:
                    cfg["mensajes_enlazados"].pop(k, None)

        if hubo_cambios or enlaces_msg:
            actualizar_guild_cfg(message.guild.id, cfg)


def registrar_comandos(client: Bot) -> None:
    if client._registrado:
        return
    client._registrado = True

    opciones_idiomas = [
        app_commands.Choice(name=f"{nombre} ({codigo})", value=codigo)
        for codigo, nombre in IDIOMAS_DISPONIBLES.items()
    ]

    @client.tree.command(name="ayuda", description="Comandos disponibles.")
    async def ayuda(interaction: discord.Interaction):
        embed = embed_ui(
            "Comandos",
            "Base en Español; los espejos se crean solo para los demás idiomas.",
            COLOR_PRINCIPAL,
            interaction.guild,
        )
        embed.add_field(
            name="Roles y filtros",
            value=(
                "`/anadir-rol-idioma` — liga rol e idioma\n"
                "`/veridiomas` — lista idiomas y roles\n"
                "`/excluir-canal` — excluye o mete canales/categorías\n"
                "`/ver-excluidos` — lista lo excluido"
            ),
            inline=False,
        )
        embed.add_field(
            name="Canales",
            value=(
                "`/duplicar-canales` — crea espejos e historial\n"
                "`/duplicando` — activa/desactiva duplicado automático al crear canales\n"
                "`/eliminar-duplicados` — borra espejos y limpia\n"
                "`/idioma` — cambia nombres y temas\n"
                "`/ping` — latencia"
            ),
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @client.tree.command(name="ping", description="Revisa si responde.")
    async def ping(interaction: discord.Interaction):
        ms = round(client.latency * 1000)
        embed = embed_ui("Ping", f"`{ms} ms`", COLOR_OK, interaction.guild)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @client.tree.command(
        name="anadir-rol-idioma",
        description="Liga un rol con un idioma.",
    )
    @app_commands.describe(rol="Rol", idioma="Idioma")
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

        nombre = IDIOMAS_DISPONIBLES[idioma.value]
        extra = (
            " (usa los canales base del servidor)"
            if idioma.value == IDIOMA_BASE
            else ""
        )
        embed = embed_ui(
            "Listo",
            f"{rol.mention} -> **{nombre}** (`{idioma.value}`){extra}",
            COLOR_OK,
            interaction.guild,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @client.tree.command(
        name="veridiomas",
        description="Muestra idiomas y roles.",
    )
    async def veridiomas(interaction: discord.Interaction):
        cfg = obtener_guild_cfg(interaction.guild_id)
        lineas = []
        for codigo, nombre in IDIOMAS_DISPONIBLES.items():
            role_ids = cfg["roles_idioma"].get(codigo, [])
            menciones = [
                f"<@&{rid}>"
                for rid in role_ids
                if interaction.guild and interaction.guild.get_role(rid)
            ]
            roles_txt = ", ".join(menciones) if menciones else "sin rol"
            etiqueta = " [base]" if codigo == IDIOMA_BASE else ""
            lineas.append(f"**{nombre}** (`{codigo}`){etiqueta} — {roles_txt}")

        embed = embed_ui("Idiomas", "\n".join(lineas), COLOR_PRINCIPAL, interaction.guild)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @client.tree.command(
        name="excluir-canal",
        description="Excluye o reincorpora canales o categorías.",
    )
    @app_commands.describe(
        canales="Menciones, IDs o nombres (coma o espacio)",
        excluir="True para excluir, False para incluir",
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
            embed = embed_ui(
                "Nada encontrado",
                f"No hubo coincidencias en `{canales}`.",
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

        estado = "Excluidos" if excluir else "Incluidos"
        desc = f"**{estado}:** {', '.join(afectados)}"
        if no_encontrados:
            desc += f"\n**Sin match:** {', '.join(f'`{x}`' for x in no_encontrados)}"

        embed = embed_ui("Filtros", desc, COLOR_OK, guild)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @client.tree.command(
        name="ver-excluidos",
        description="Lista canales y categorías excluidos.",
    )
    async def ver_excluidos(interaction: discord.Interaction):
        cfg = obtener_guild_cfg(interaction.guild_id)
        if not cfg["excluidos"]:
            embed = embed_ui("Excluidos", "Vacío.", COLOR_PRINCIPAL, interaction.guild)
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        items = []
        for cid in cfg["excluidos"]:
            ch = interaction.guild.get_channel(cid) if interaction.guild else None
            items.append(f"- {ch.mention if ch else f'`{cid}`'}")

        embed = embed_ui("Excluidos", "\n".join(items), COLOR_PRINCIPAL, interaction.guild)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @client.tree.command(
        name="duplicando",
        description="Activa o desactiva la creación automática de espejos al crear canales.",
    )
    @app_commands.describe(
        activar="True para activar, False para desactivar",
        categorias="Opcional: categorías a vigilar separadas por coma (ej: Información, Condo)",
    )
    @app_commands.checks.has_permissions(manage_channels=True)
    async def duplicando_cmd(
        interaction: discord.Interaction,
        activar: bool = True,
        categorias: Optional[str] = None,
    ):
        guild = interaction.guild
        cfg = obtener_guild_cfg(guild.id)

        categorias_filtradas: List[discord.CategoryChannel] = []
        no_encontradas: List[str] = []

        if categorias and categorias.strip():
            nombres = [n.strip() for n in categorias.split(",") if n.strip()]
            vistos = set()
            for nombre in nombres:
                cat = buscar_categoria(guild, nombre)
                if cat is not None:
                    if cat.id not in vistos:
                        vistos.add(cat.id)
                        categorias_filtradas.append(cat)
                else:
                    no_encontradas.append(nombre)

            if not categorias_filtradas:
                embed = embed_ui(
                    "Categoría no encontrada",
                    f"No existe `{categorias}`.",
                    COLOR_AVISO,
                    guild,
                )
                await interaction.response.send_message(embed=embed, ephemeral=True)
                return

            cfg["categorias_vigiladas"] = [c.id for c in categorias_filtradas]

        cfg["auto_duplicar"] = activar
        actualizar_guild_cfg(guild.id, cfg)

        vigiladas_objs = [
            guild.get_channel(cid)
            for cid in cfg.get("categorias_vigiladas", [])
            if guild.get_channel(cid) is not None
        ]
        cats_txt = (
            ", ".join(c.name for c in vigiladas_objs)
            if vigiladas_objs
            else "todas las categorías"
        )

        estado_txt = "Activado" if activar else "Desactivado"
        desc = f"Estado: **{estado_txt}**\nCategorías vigiladas: {cats_txt}"
        if no_encontradas:
            desc += f"\nNo encontradas: {', '.join(f'`{x}`' for x in no_encontradas)}"

        embed = embed_ui(
            "Duplicado automático",
            desc,
            COLOR_OK if activar else COLOR_AVISO,
            guild,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @client.tree.command(
        name="duplicar-canales",
        description="Crea espejos en su categoría y activa la vigilancia automática.",
    )
    @app_commands.describe(
        ocultar_origen="Oculta los canales base a los roles de otros idiomas",
        categorias="Opcional: categorías separadas por coma (ej: Información, Condo)",
        historial_limite="Mensajes previos a copiar (0-100)",
    )
    @app_commands.checks.has_permissions(manage_channels=True)
    async def duplicar_canales(
        interaction: discord.Interaction,
        ocultar_origen: bool = True,
        categorias: Optional[str] = None,
        historial_limite: int = 25,
    ):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        cfg = obtener_guild_cfg(guild.id)
        limite_hist = max(0, min(historial_limite, 100))

        roles_espanol = [
            guild.get_role(rid)
            for rid in cfg["roles_idioma"].get(IDIOMA_BASE, [])
            if guild.get_role(rid) is not None
        ]
        ids_roles_espanol = {r.id for r in roles_espanol}

        idiomas_objetivo: Dict[str, List[discord.Role]] = {}
        for lang_code, role_ids in cfg["roles_idioma"].items():
            if lang_code == IDIOMA_BASE:
                continue
            roles_validos = [
                guild.get_role(rid)
                for rid in role_ids
                if guild.get_role(rid) is not None and rid not in ids_roles_espanol
            ]
            if roles_validos:
                idiomas_objetivo[lang_code] = roles_validos

        if not idiomas_objetivo:
            embed = embed_ui(
                "Faltan roles",
                "Usa `/anadir-rol-idioma` en otro idioma distinto a Español.",
                COLOR_AVISO,
                guild,
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        categorias_filtradas: List[discord.CategoryChannel] = []
        no_encontradas: List[str] = []

        if categorias and categorias.strip():
            nombres = [n.strip() for n in categorias.split(",") if n.strip()]
            vistos = set()
            for nombre in nombres:
                cat = buscar_categoria(guild, nombre)
                if cat is not None:
                    if cat.id not in vistos:
                        vistos.add(cat.id)
                        categorias_filtradas.append(cat)
                else:
                    no_encontradas.append(nombre)

            if not categorias_filtradas:
                embed = embed_ui(
                    "Categoría no encontrada",
                    f"No existe `{categorias}`.",
                    COLOR_AVISO,
                    guild,
                )
                await interaction.followup.send(embed=embed, ephemeral=True)
                return

        ids_filtradas = {c.id for c in categorias_filtradas}

        cfg["categorias_vigiladas"] = [c.id for c in categorias_filtradas]
        cfg["auto_duplicar"] = True

        todos_roles_vinculados = set()
        for rids in cfg["roles_idioma"].values():
            todos_roles_vinculados.update(rids)

        categorias_extra: Dict[int, List[discord.CategoryChannel]] = {}
        creados = 0
        actualizados = 0
        origenes_ocultos = 0
        fallos_origen = 0
        mensajes_copiados = 0
        omitidos_limite = 0

        for canal in list(guild.text_channels):
            if len(guild.channels) >= 495:
                break
            if canal.id in cfg["espejos_ids"] or es_canal_espejo_por_nombre(canal.name):
                continue
            if esta_excluido(canal, cfg["excluidos"]):
                continue

            if ids_filtradas:
                if not canal.category or canal.category.id not in ids_filtradas:
                    continue

            try:
                c, a, o, f, m = await crear_o_actualizar_espejos_de_canal(
                    guild=guild,
                    canal=canal,
                    cfg=cfg,
                    idiomas_objetivo=idiomas_objetivo,
                    roles_espanol=roles_espanol,
                    todos_roles_vinculados=todos_roles_vinculados,
                    categorias_extra=categorias_extra,
                    ocultar_origen=ocultar_origen,
                    historial_limite=limite_hist,
                )
                creados += c
                actualizados += a
                origenes_ocultos += o
                fallos_origen += f
                mensajes_copiados += m
            except discord.Forbidden:
                embed = embed_ui(
                    "Sin permisos",
                    f"No pude crear espejos para `{canal.name}`.",
                    COLOR_ERROR,
                    guild,
                )
                await interaction.followup.send(embed=embed, ephemeral=True)
                return
            except discord.HTTPException:
                omitidos_limite += 1

        actualizar_guild_cfg(guild.id, cfg)
        cats_txt = (
            ", ".join(c.name for c in categorias_filtradas)
            if categorias_filtradas
            else "todas"
        )
        desc = (
            f"Base: **Español** (sin duplicar)\n"
            f"Categorías: {cats_txt}\n"
            f"Vigilancia automática: **Activada**\n"
            f"Creados: `{creados}` | Actualizados: `{actualizados}`\n"
            f"Historial: `{mensajes_copiados}`\n"
            f"Ocultos en origen: `{origenes_ocultos}`"
        )
        if no_encontradas:
            desc += f"\nNo encontradas: {', '.join(f'`{x}`' for x in no_encontradas)}"
        if fallos_origen:
            desc += f" | Sin permiso: `{fallos_origen}`"
        if omitidos_limite:
            desc += f"\nOmitidos por límite: `{omitidos_limite}`"

        embed = embed_ui(
            "Listo",
            desc,
            COLOR_OK
            if (fallos_origen == 0 and omitidos_limite == 0 and not no_encontradas)
            else COLOR_AVISO,
            guild,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @client.tree.command(
        name="eliminar-duplicados",
        description="Borra los canales espejo y limpia el registro.",
    )
    @app_commands.describe(
        restaurar_origen="Quita el bloqueo view_channel en originales",
        incluir_huerfanos="Borra también canales con sufijo de idioma",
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
                canal.name.endswith(f"-{code}") for code in CODIGOS_ESPEJO
            )
            if not (es_registrado or es_huerfano):
                continue

            try:
                await canal.delete(reason="Limpieza de espejos")
                eliminados += 1
                ids_borrados.add(canal.id)
                await asyncio.sleep(0.5)
            except discord.Forbidden:
                fallos += 1
            except Exception as e:
                print(f"[borrar {canal.id}]: {e}")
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
                for lang_code, role_ids in cfg.get("roles_idioma", {}).items():
                    if lang_code == IDIOMA_BASE:
                        continue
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
        cfg["mensajes_enlazados"] = {}
        for cid in list(cfg.get("mensajes_traducidos", {}).keys()):
            if cid.isdigit() and int(cid) in ids_borrados:
                cfg["mensajes_traducidos"].pop(cid, None)
        actualizar_guild_cfg(guild.id, cfg)

        desc = f"Borrados: `{eliminados}`"
        if fallos:
            desc += f" | Sin permiso: `{fallos}`"
        if restaurar_origen:
            desc += f"\nPermisos restaurados: `{restaurados}`"

        embed = embed_ui(
            "Limpieza hecha",
            desc,
            COLOR_OK if fallos == 0 else COLOR_AVISO,
            guild,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @client.tree.command(
        name="idioma",
        description="Traduce nombres y temas de canales no excluidos.",
    )
    @app_commands.describe(idioma="Idioma destino")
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
            embed = embed_ui(
                "Falta idioma",
                "Elige `idioma` o ten un rol ligado.",
                COLOR_AVISO,
                guild,
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        actualizados = 0
        for canal in list(guild.text_channels):
            if canal.id in cfg["espejos_ids"] or esta_excluido(canal, cfg["excluidos"]):
                continue

            trad_nombre = await traducir_texto(canal.name, destino, origen=IDIOMA_BASE)
            nuevo_nombre = limpiar_nombre_canal(trad_nombre or canal.name)
            nuevo_tema = (
                await traducir_texto(canal.topic, destino, origen=IDIOMA_BASE)
                if canal.topic
                else None
            )
            tema_final = nuevo_tema or canal.topic

            try:
                await canal.edit(
                    name=nuevo_nombre[:100],
                    topic=tema_final[:1024] if tema_final else None,
                )
                actualizados += 1
                await asyncio.sleep(1.2)
            except Exception as e:
                print(f"editar {canal.id}: {e}")

        nombre_lang = IDIOMAS_DISPONIBLES.get(destino, destino)
        embed = embed_ui(
            "Listo",
            f"Idioma: **{nombre_lang}**\nCanales: `{actualizados}`",
            COLOR_OK,
            guild,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @client.tree.error
    async def on_app_command_error(
        interaction: discord.Interaction, error: app_commands.AppCommandError
    ):
        original = getattr(error, "original", error)
        if isinstance(error, app_commands.MissingPermissions):
            msg = "Te faltan permisos para esto."
        elif isinstance(original, discord.Forbidden):
            msg = "Sin permisos (403). Revisa el rol del bot y su posición."
        else:
            msg = f"`{error}`"

        embed = embed_ui("Error", msg, COLOR_ERROR, interaction.guild)
        try:
            if interaction.response.is_done():
                await interaction.followup.send(embed=embed, ephemeral=True)
            else:
                await interaction.response.send_message(embed=embed, ephemeral=True)
        except discord.HTTPException as exc:
            print(f"error respuesta: {exc}")


# ==========================================
# HEALTH CHECK RENDER
# ==========================================
async def iniciar_web_server() -> web.AppRunner:
    app = web.Application()

    async def handle_ok(request):
        return web.Response(text="ok")

    app.router.add_get("/", handle_ok)
    app.router.add_get("/health", handle_ok)

    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"http en 0.0.0.0:{port}")
    return runner


# ==========================================
# MAIN
# ==========================================
async def main():
    token = os.environ.get("DISCORD_TOKEN", "").strip()
    if not token:
        raise RuntimeError("Falta DISCORD_TOKEN.")

    runner = await iniciar_web_server()

    try:
        client = Bot(con_intents_privilegiados=True)
        registrar_comandos(client)
        try:
            await client.start(token)
        except discord.errors.PrivilegedIntentsRequired:
            print("reintentando sin intents privilegiados...")
            await client.close()
            client = Bot(con_intents_privilegiados=False)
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
