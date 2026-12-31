import asyncio
import html
import json
import os
import re
import traceback
import unicodedata
from typing import Dict, List, Optional, Tuple

import aiohttp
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
    "en": "English",
    "pt": "Português",
    "fr": "Français",
    "de": "Deutsch",
    "it": "Italiano",
    "ja": "日本語",
    "ru": "Русский",
}

CODIGOS_ESPEJO = tuple(c for c in IDIOMAS_DISPONIBLES if c != IDIOMA_BASE)

COLOR_PRINCIPAL = 0x2B2D31
COLOR_OK = 0x23A55A
COLOR_AVISO = 0xEAB308
COLOR_ERROR = 0xEF4444

_TOKEN_RE = re.compile(r"(https?://\S+|<[@#&!~]?\d+>|:[a-zA-Z0-9_]+:)")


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
    try:
        with open(ARCHIVO_CONFIG, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"[cfg-save-err]: {e}")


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
# TRADUCCIÓN MULTIMOTOR
# ==========================================
def _proteger_tokens(texto: str) -> Tuple[str, Dict[str, str]]:
    mapa: Dict[str, str] = {}

    def _repl(match: re.Match) -> str:
        clave = f"ZZTOK{len(mapa)}ZZ"
        mapa[clave] = match.group(0)
        return clave

    return _TOKEN_RE.sub(_repl, texto), mapa


def _restaurar_tokens(texto: str, mapa: Dict[str, str]) -> str:
    for clave, original in mapa.items():
        texto = re.sub(rf"\b{re.escape(clave)}\b", original, texto)
        texto = texto.replace(clave, original)
    return texto


def _traducir_google_sync(texto: str, origen: str, destino: str) -> Optional[str]:
    try:
        res = GoogleTranslator(source=origen, target=destino).translate(texto)
        if res and res.strip():
            return res.strip()
    except Exception:
        return None
    return None


async def _traducir_google_http(
    session: aiohttp.ClientSession, texto: str, origen: str, destino: str
) -> Optional[str]:
    url = "https://translate.googleapis.com/translate_a/single"
    params = {
        "client": "gtx",
        "sl": origen,
        "tl": destino,
        "dt": "t",
        "q": texto,
    }
    try:
        async with session.get(url, params=params) as resp:
            if resp.status != 200:
                return None
            data = await resp.json(content_type=None)
            if not isinstance(data, list) or not data or not isinstance(data[0], list):
                return None
            partes = [
                fila[0]
                for fila in data[0]
                if isinstance(fila, list) and fila and fila[0]
            ]
            unido = "".join(partes).strip()
            return unido or None
    except Exception:
        return None


async def _traducir_mymemory_http(
    session: aiohttp.ClientSession, texto: str, origen: str, destino: str
) -> Optional[str]:
    url = "https://api.mymemory.translated.net/get"
    params = {"q": texto, "langpair": f"{origen}|{destino}"}
    try:
        async with session.get(url, params=params) as resp:
            if resp.status != 200:
                return None
            data = await resp.json(content_type=None)
            trad = (data.get("responseData") or {}).get("translatedText")
            if not trad:
                return None
            limpio = trad.strip()
            if not limpio or "MYMEMORY WARNING" in limpio.upper():
                return None
            return limpio
    except Exception:
        return None


async def traducir_texto(
    texto: str, destino: str, origen: str = IDIOMA_BASE
) -> Optional[str]:
    if not texto or not texto.strip():
        return None
    if destino == origen:
        return texto.strip()

    original_limpio = texto.strip()
    protegido, mapa = _proteger_tokens(original_limpio)
    candidatos: List[str] = []

    for src in (origen, "auto"):
        res = await asyncio.to_thread(_traducir_google_sync, protegido, src, destino)
        if res:
            limpio = html.unescape(_restaurar_tokens(res, mapa)).strip()
            if limpio:
                if limpio.lower() != original_limpio.lower():
                    return limpio
                candidatos.append(limpio)

    timeout = aiohttp.ClientTimeout(total=8)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for src in (origen, "auto"):
            res = await _traducir_google_http(session, protegido, src, destino)
            if res:
                limpio = html.unescape(_restaurar_tokens(res, mapa)).strip()
                if limpio:
                    if limpio.lower() != original_limpio.lower():
                        return limpio
                    candidatos.append(limpio)

        res_mm = await _traducir_mymemory_http(session, protegido, origen, destino)
        if res_mm:
            limpio = html.unescape(_restaurar_tokens(res_mm, mapa)).strip()
            if limpio:
                if limpio.lower() != original_limpio.lower():
                    return limpio
                candidatos.append(limpio)

    return candidatos[0] if candidatos else None


# ==========================================
# WEBHOOKS Y CANALES
# ==========================================
async def obtener_o_crear_webhook(canal: discord.TextChannel) -> Optional[discord.Webhook]:
    try:
        webhooks = await canal.webhooks()
        propio = discord.utils.get(webhooks, name="Relay")
        if propio:
            return propio
        return await canal.create_webhook(name="Relay")
    except discord.Forbidden:
        print(f"[webhook-perm] sin Manage Webhooks en #{canal.name}")
        return None
    except Exception as e:
        print(f"[webhook-get-err #{canal.name}]: {e}")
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
    contenido_texto = ""
    if texto and texto.strip():
        texto_traducido = await traducir_texto(texto, lang_code, origen=IDIOMA_BASE)
        if texto_traducido:
            contenido_texto = texto_traducido
        elif permitir_fallback_sin_traducir:
            contenido_texto = texto.strip()
            print(f"[relay-fallback] {IDIOMA_BASE}->{lang_code} en #{destino_ch.name}")
        else:
            print(f"[relay-skip] sin traduccion {IDIOMA_BASE}->{lang_code} en #{destino_ch.name}")
            return None

    partes: List[str] = []
    if contenido_texto:
        partes.append(contenido_texto)
    if adjuntos_urls:
        partes.append("\n".join(adjuntos_urls))

    if not partes:
        return None

    contenido = "\n".join(partes)[:2000]
    webhook = await obtener_o_crear_webhook(destino_ch)

    if webhook:
        try:
            msg_enviado = await webhook.send(
                content=contenido,
                username=autor_nombre[:80],
                avatar_url=avatar_url,
                wait=True,
            )
            print(f"[relay-ok] -> #{destino_ch.name} ({lang_code})")
            return msg_enviado.id if msg_enviado else None
        except discord.HTTPException as e:
            print(f"[webhook-err #{destino_ch.name}]: {e}")

    try:
        msg_enviado = await destino_ch.send(f"**{autor_nombre}:** {contenido}")
        print(f"[relay-msg-ok] -> #{destino_ch.name} ({lang_code})")
        return msg_enviado.id
    except discord.HTTPException as e:
        print(f"[send-err #{destino_ch.name}]: {e}")
        return None


def limpiar_nombre_canal(nombre: str) -> str:
    limpio = nombre.strip().lower().replace(" ", "-")
    permitidos = "".join(c for c in limpio if c.isalnum() or c in "-_")
    return permitidos[:100] if permitidos else "canal"


async def construir_nombre_espejo(nombre_base: str, lang_code: str) -> str:
    trad = await traducir_texto(nombre_base, lang_code, origen=IDIOMA_BASE)
    return limpiar_nombre_canal(trad or nombre_base)[:100]


def es_canal_espejo_por_sufijo(nombre: str) -> Optional[str]:
    for code in CODIGOS_ESPEJO:
        if nombre.endswith(f"-{code}"):
            return code
    return None


def es_canal_espejo(channel: discord.TextChannel, cfg: dict) -> bool:
    if channel.id in cfg.get("espejos_ids", []):
        return True
    for mapa in cfg.get("espejos", {}).values():
        if channel.id in mapa.values():
            return True
    return False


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
    encontrados: Dict[str, int] = {}
    nombre_orig_norm = normalizar_texto(canal.name)
    cat_orig_norm = normalizar_texto(canal.category.name) if canal.category else None

    nombres_esperados: Dict[str, str] = {}
    for code in CODIGOS_ESPEJO:
        nombres_esperados[code] = normalizar_texto(
            await construir_nombre_espejo(canal.name, code)
        )

    candidatos_misma_cat: List[discord.TextChannel] = []
    candidatos_guild: List[discord.TextChannel] = []

    for ch in guild.text_channels:
        if ch.id == canal.id:
            continue
        candidatos_guild.append(ch)
        if cat_orig_norm and ch.category:
            cat_ch_norm = normalizar_texto(ch.category.name)
            if cat_ch_norm == cat_orig_norm or cat_ch_norm.startswith(f"{cat_orig_norm}-"):
                candidatos_misma_cat.append(ch)
        elif cat_orig_norm is None and ch.category is None:
            candidatos_misma_cat.append(ch)

    usados = {canal.id}
    for pool in (candidatos_misma_cat, candidatos_guild):
        for ch in pool:
            if ch.id in usados:
                continue
            ch_norm = normalizar_texto(ch.name)
            for code, esperado_norm in nombres_esperados.items():
                if code in encontrados or not esperado_norm:
                    continue
                if ch_norm == esperado_norm or ch_norm == f"{esperado_norm}-{code}":
                    if esperado_norm == nombre_orig_norm:
                        ow_default = ch.overwrites_for(guild.default_role)
                        if ow_default.view_channel is not False:
                            continue
                    encontrados[code] = ch.id
                    usados.add(ch.id)
                    break

    if encontrados:
        cfg["espejos"][str(canal.id)] = encontrados
        for cid in encontrados.values():
            if cid not in cfg["espejos_ids"]:
                cfg["espejos_ids"].append(cid)
        actualizar_guild_cfg(guild.id, cfg)

    return encontrados


async def copiar_historial_a_espejo(
    canal_origen: discord.TextChannel,
    canal_espejo: discord.TextChannel,
    lang_code: str,
    cfg: dict,
    limite: int = 100,
) -> int:
    if limite <= 0:
        return 0

    clave_hist = str(canal_espejo.id)
    cfg["mensajes_traducidos"].setdefault(clave_hist, [])
    ya_enviados = set(cfg["mensajes_traducidos"][clave_hist])
    copiados = 0

    try:
        mensajes_previos = [
            m
            async for m in canal_origen.history(limit=limite, oldest_first=True)
            if not m.author.bot
            and m.webhook_id is None
            and ((m.content and m.content.strip()) or m.attachments)
        ]
    except discord.Forbidden:
        return 0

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
                copiados += 1
                await asyncio.sleep(0.7)
        except discord.Forbidden:
            break
        except Exception:
            pass

    cfg["mensajes_traducidos"][clave_hist] = list(ya_enviados)[-1000:]
    return copiados


async def crear_o_actualizar_espejos_de_canal(
    guild: discord.Guild,
    canal: discord.TextChannel,
    cfg: dict,
    idiomas_objetivo: Dict[str, List[discord.Role]],
    roles_espanol: List[discord.Role],
    todos_roles_vinculados: set,
    categorias_extra: Dict[int, List[discord.CategoryChannel]],
    ocultar_origen: bool = True,
    historial_limite: int = 100,
) -> Tuple[int, int, int, int, int]:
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

        nombre_final = await construir_nombre_espejo(canal.name, lang_code)
        espejo_existente_id = cfg["espejos"][origen_id].get(lang_code)
        espejo_existente = (
            guild.get_channel(espejo_existente_id) if espejo_existente_id else None
        )

        if isinstance(espejo_existente, discord.TextChannel):
            try:
                await espejo_existente.edit(
                    name=nombre_final,
                    category=categoria_destino,
                    overwrites=overwrites_espejo,
                )
                actualizados += 1
            except discord.HTTPException:
                pass
            canal_espejo = espejo_existente
        else:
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
            mensajes_copiados += await copiar_historial_a_espejo(
                canal_origen=canal,
                canal_espejo=canal_espejo,
                lang_code=lang_code,
                cfg=cfg,
                limite=historial_limite,
            )

    return creados, actualizados, origenes_ocultos, fallos_origen, mensajes_copiados


async def borrar_mensajes_enlazados(guild: discord.Guild, message_id: int) -> None:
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
                except Exception:
                    pass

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
            await self.tree.sync(guild=guild)
        except Exception:
            pass

    async def on_ready(self):
        print(f"[online] {self.user} | intents_priv={self.intents_privilegiados}")
        try:
            await self.http.bulk_upsert_global_commands(self.application_id, [])
        except Exception:
            pass

        for guild in self.guilds:
            await self.sync_guild(guild)

    async def on_guild_join(self, guild: discord.Guild):
        await self.sync_guild(guild)

    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel):
        if not isinstance(channel, discord.TextChannel):
            return
        if channel.id in self._canales_en_proceso:
            return

        guild = channel.guild
        cfg = obtener_guild_cfg(guild.id)

        if not cfg.get("auto_duplicar", False):
            return
        if es_canal_espejo(channel, cfg):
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
                historial_limite=100,
            )
            actualizar_guild_cfg(guild.id, cfg)
        except Exception as e:
            print(f"[auto-dup-err #{channel.name}]: {e}")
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
            return

        cfg = obtener_guild_cfg(message.guild.id)

        if es_canal_espejo(message.channel, cfg):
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
            except Exception as e:
                print(f"[relay-err #{destino_ch.name}]: {e}")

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
                        except Exception as e:
                            print(f"[relay-rediscover-err #{destino_ch.name}]: {e}")

        if enlaces_msg:
            cfg["mensajes_enlazados"][str(message.id)] = enlaces_msg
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
            "Base en Español; cada idioma tiene sus propios canales con nombre traducido.",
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
                "`/duplicar-canales` — crea espejos con nombre traducido e historial\n"
                "`/traducir-historial` — traduce mensajes anteriores a sus espejos\n"
                "`/duplicando` — activa/desactiva duplicado automático al crear canales\n"
                "`/eliminar-duplicados` — borra espejos y limpia\n"
                "`/idioma` — traduce nombres y temas de un idioma\n"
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

    @client.tree.command(name="veridiomas", description="Muestra idiomas y roles.")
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
        name="ver-excluidos", description="Lista canales y categorías excluidos."
    )
    async def ver_excluidos(interaction: discord.Interaction):
        cfg = obtener_guild_cfg(interaction.guild_id)
        if not cfg["excluidos"]:
            embed = embed_ui("Excluidos", "Vacío.", COLOR_PRINCIPAL, interaction.guild)
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        items = [
            f"- {interaction.guild.get_channel(cid).mention if interaction.guild and interaction.guild.get_channel(cid) else f'`{cid}`'}"
            for cid in cfg["excluidos"]
        ]
        embed = embed_ui("Excluidos", "\n".join(items), COLOR_PRINCIPAL, interaction.guild)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @client.tree.command(
        name="duplicando",
        description="Activa o desactiva la creación automática de espejos al crear canales.",
    )
    @app_commands.describe(
        activar="True para activar, False para desactivar",
        categorias="Opcional: categorías a vigilar separadas por coma",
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
        description="Crea espejos con nombre traducido, copia historial y activa vigilancia.",
    )
    @app_commands.describe(
        ocultar_origen="Oculta los canales base a los roles de otros idiomas",
        categorias="Opcional: categorías separadas por coma",
        historial_limite="Mensajes anteriores a traducir y copiar (0-500)",
    )
    @app_commands.checks.has_permissions(manage_channels=True)
    async def duplicar_canales(
        interaction: discord.Interaction,
        ocultar_origen: bool = True,
        categorias: Optional[str] = None,
        historial_limite: int = 100,
    ):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        cfg = obtener_guild_cfg(guild.id)
        limite_hist = max(0, min(historial_limite, 500))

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
        creados = actualizados = origenes_ocultos = fallos_origen = mensajes_copiados = omitidos_limite = 0

        for canal in list(guild.text_channels):
            if len(guild.channels) >= 495:
                break
            if es_canal_espejo(canal, cfg):
                continue
            if esta_excluido(canal, cfg["excluidos"]):
                continue
            if ids_filtradas and (
                not canal.category or canal.category.id not in ids_filtradas
            ):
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
        name="traducir-historial",
        description="Traduce y reenvía mensajes anteriores de canales base a sus espejos.",
    )
    @app_commands.describe(
        canal="Canal base específico (opcional; si lo omites, revisa todos)",
        limite="Cantidad de mensajes anteriores por canal (1-500)",
    )
    @app_commands.checks.has_permissions(manage_channels=True)
    async def traducir_historial_cmd(
        interaction: discord.Interaction,
        canal: Optional[discord.TextChannel] = None,
        limite: int = 100,
    ):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if not guild:
            return

        cfg = obtener_guild_cfg(guild.id)
        limite_real = max(1, min(limite, 500))
        espejos_map = cfg.get("espejos", {})

        if not espejos_map:
            embed = embed_ui(
                "Sin espejos",
                "Primero ejecuta `/duplicar-canales`.",
                COLOR_AVISO,
                guild,
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        origenes: List[discord.TextChannel] = []
        if canal:
            if es_canal_espejo(canal, cfg):
                embed = embed_ui(
                    "Canal espejo",
                    "Elige un canal base, no un espejo.",
                    COLOR_AVISO,
                    guild,
                )
                await interaction.followup.send(embed=embed, ephemeral=True)
                return
            origenes.append(canal)
        else:
            for orig_id in espejos_map.keys():
                if orig_id.isdigit():
                    ch = guild.get_channel(int(orig_id))
                    if isinstance(ch, discord.TextChannel) and not esta_excluido(
                        ch, cfg["excluidos"]
                    ):
                        origenes.append(ch)

        copiados = 0
        for ch_orig in origenes:
            mapa = espejos_map.get(str(ch_orig.id), {})
            for lang_code, esp_id in mapa.items():
                if lang_code == IDIOMA_BASE:
                    continue
                ch_esp = guild.get_channel(int(esp_id))
                if not isinstance(ch_esp, discord.TextChannel):
                    continue
                copiados += await copiar_historial_a_espejo(
                    canal_origen=ch_orig,
                    canal_espejo=ch_esp,
                    lang_code=lang_code,
                    cfg=cfg,
                    limite=limite_real,
                )

        actualizar_guild_cfg(guild.id, cfg)
        embed = embed_ui(
            "Historial traducido",
            f"Mensajes anteriores enviados: `{copiados}`",
            COLOR_OK,
            guild,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @client.tree.command(
        name="eliminar-duplicados",
        description="Borra los canales espejo y limpia el registro.",
    )
    @app_commands.describe(
        restaurar_origen="Quita el bloqueo view_channel en originales",
        incluir_huerfanos="Borra también canales con sufijo antiguo (-en, -pt, etc.)",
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

        eliminados = fallos = 0
        ids_borrados = set()

        for canal in list(guild.text_channels):
            es_registrado = canal.id in ids_espejos_json
            es_huerfano = incluir_huerfanos and (
                es_canal_espejo_por_sufijo(canal.name) is not None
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
            except Exception:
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
        description="Traduce nombres y temas de los canales del idioma seleccionado.",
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
        if not guild:
            return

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
        omitidos = 0

        if destino != IDIOMA_BASE and cfg.get("espejos"):
            for orig_id, mapa in list(cfg["espejos"].items()):
                ch_orig = guild.get_channel(int(orig_id)) if orig_id.isdigit() else None
                ch_esp_id = mapa.get(destino)
                ch_esp = guild.get_channel(int(ch_esp_id)) if ch_esp_id else None
                if not isinstance(ch_orig, discord.TextChannel) or not isinstance(
                    ch_esp, discord.TextChannel
                ):
                    continue
                if esta_excluido(ch_orig, cfg["excluidos"]):
                    continue

                nuevo_nombre = await construir_nombre_espejo(ch_orig.name, destino)
                nuevo_tema = (
                    await traducir_texto(ch_orig.topic, destino, origen=IDIOMA_BASE)
                    if ch_orig.topic
                    else None
                )
                tema_final = nuevo_tema or ch_orig.topic
                try:
                    await ch_esp.edit(
                        name=nuevo_nombre[:100],
                        topic=tema_final[:1024] if tema_final else None,
                    )
                    actualizados += 1
                    await asyncio.sleep(1.5)
                except Exception:
                    omitidos += 1
        else:
            for canal in list(guild.text_channels):
                if es_canal_espejo(canal, cfg) or esta_excluido(
                    canal, cfg["excluidos"]
                ):
                    continue

                nuevo_nombre = (
                    limpiar_nombre_canal(canal.name)
                    if destino == IDIOMA_BASE
                    else await construir_nombre_espejo(canal.name, destino)
                )
                nuevo_tema = (
                    canal.topic
                    if destino == IDIOMA_BASE
                    else (
                        await traducir_texto(canal.topic, destino, origen=IDIOMA_BASE)
                        if canal.topic
                        else None
                    )
                )
                tema_final = nuevo_tema or canal.topic

                try:
                    await canal.edit(
                        name=nuevo_nombre[:100],
                        topic=tema_final[:1024] if tema_final else None,
                    )
                    actualizados += 1
                    await asyncio.sleep(1.5)
                except Exception:
                    omitidos += 1

        nombre_lang = IDIOMAS_DISPONIBLES.get(destino, destino)
        desc = f"Idioma: **{nombre_lang}**\nCanales actualizados: `{actualizados}`"
        if omitidos:
            desc += f"\nOmitidos (límite de cambios de Discord o permisos): `{omitidos}`"

        embed = embed_ui(
            "Listo",
            desc,
            COLOR_OK if omitidos == 0 else COLOR_AVISO,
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
        except discord.HTTPException:
            pass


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
