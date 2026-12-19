#!/usr/bin/env python3
"""Torre — assistente de voz que roda no PC (sem IA na nuvem, sem gastar créditos).

  ouvir    fica escutando; diga "Torre" + o pedido (ex.: "Torre, como está o mar?")
  bom-dia  fala o resumo do dia: data, clima, remada e e-mails (uma vez por dia com --uma-vez)
  falar    fala o texto dado:  python3 jarvis.py falar "olá"
  clima | remada | emails | hora   respondem só aquilo (em voz; --texto só escreve)
  treino   Torre × Inspetor (duas IAs, Gemini): tour interno curto + melhorias em treino/  (treino 8 = 8 falas)

Peças, todas dentro desta pasta (modelos/):
  Vosk (reconhecimento de voz offline) · Piper + voz pt_BR "faber" (fala offline)
  Clima e mar: Open-Meteo (grátis, sem cadastro; mesmos modelos GFS/ICON que o Windguru mostra)
  E-mails: IMAP direto da caixa de entrada (só remetente e assunto; nada vai para IA nenhuma)
"""
import atexit
import ctypes
import email
import email.header
import email.message
import email.utils
import html
import imaplib
import json
import os
import re
import shutil
import smtplib
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import date, datetime
from pathlib import Path

AQUI = Path(__file__).resolve().parent
MOD = AQUI / "modelos"
CONF = json.loads((AQUI / "config.json").read_text(encoding="utf-8"))
ESTADO = AQUI / ".estado.json"
SO_TEXTO = "--texto" in sys.argv

DIAS = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
         "agosto", "setembro", "outubro", "novembro", "dezembro"]
TEMPO = {0: "céu limpo", 1: "quase sem nuvens", 2: "parcialmente nublado", 3: "nublado",
         45: "neblina", 48: "neblina", 51: "garoa fraca", 53: "garoa", 55: "garoa forte",
         61: "chuva fraca", 63: "chuva", 65: "chuva forte", 80: "pancadas de chuva fracas",
         81: "pancadas de chuva", 82: "pancadas de chuva fortes", 95: "trovoadas",
         96: "trovoadas com granizo", 99: "trovoadas com granizo"}
DIRECOES = ["norte", "nordeste", "leste", "sudeste", "sul", "sudoeste", "oeste", "noroeste"]


# ------------------------------------------------------------------ HUD
# O cockpit (hud/index.html) lê este dicionário em /estado.json enquanto o modo ouvir está ligado.
HUD = {"nome": CONF["nome"], "estado": "iniciando", "ouviu": "", "falou": "", "nivel": 0, "parcial": "",
       "clima": None, "remada": None, "emails": None, "musica": "", "log": [], "term": [], "fone": None,
       "fechar": False}
PORTA_HUD = 8830
ATUALIZADO = {}  # campo do HUD -> quando foi baixado (clima e remada respondem na hora com o que já tem)
TRAVA_TERM = threading.Lock()
TRAVA_CMD = threading.Lock()  # voz e botões do celular não mexem na música ao mesmo tempo


def hud(**kw):
    HUD.update(kw)
    for campo, icone in (("ouviu", "👂"), ("falou", "🗣️")):
        if kw.get(campo):
            HUD["log"] = (HUD["log"] + [{"hora": datetime.now().strftime("%H:%M:%S"), "tipo": campo,
                                         "texto": kw[campo]}])[-8:]


def terminal(cmd, status, msg):
    """Uma linha no terminalzinho do cockpit (e no terminal de verdade): o que a Torre entendeu e o que fez.
    status: ok ✔ · info … · erro ✖ · musica ♪ · ouviu ◄"""
    agora = datetime.now().strftime("%H:%M:%S")
    icone = {"ok": "✔", "info": "…", "erro": "✖", "musica": "♪", "ouviu": "◄"}[status]
    print(f"{agora} {icone} {cmd.upper():<10} {msg}", flush=True)
    with TRAVA_TERM:
        HUD["term"] = (HUD["term"] + [{"hora": agora, "status": status, "cmd": cmd.upper(), "msg": msg}])[-40:]


def fresco(campo, func, validade=20 * 60):
    """Dado do HUD se foi baixado há pouco (resposta na hora); senão baixa de novo."""
    if HUD.get(campo) and time.time() - ATUALIZADO.get(campo, 0) < validade:
        return HUD[campo]
    HUD[campo], ATUALIZADO[campo] = func(), time.time()
    return HUD[campo]


# HUD do celular (hud/celular.html): no mesmo Wi-Fi, abra http://<IP do PC>:8830/celular e digite o PIN que o
# cockpit mostra. Só o /celular e o /estado.json saem do PC, e só com o PIN. Desligar: "celular_no_wifi": false no config.
CELULAR = {"pin": "", "endereco": "", "visto": 0.0}
ERROS_PIN = {}  # ip -> (erros, bloqueado_até): 5 erros = 1 min sem tentar


def preparar_celular():
    import secrets
    import socket
    estado = json.loads(ESTADO.read_text()) if ESTADO.exists() else {}
    if not estado.get("pin_celular"):
        estado["pin_celular"] = estado.pop("pin_fone", None) or f"{secrets.randbelow(10000):04d}"
        ESTADO.write_text(json.dumps(estado))
    CELULAR["pin"] = estado["pin_celular"]
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))  # não manda nada: só descobre o IP do PC na rede de casa
            ip = s.getsockname()[0]
    except OSError:
        ip = "IP-do-PC"
    CELULAR["endereco"] = f"{ip}:{PORTA_HUD}/celular"


def comando_celular(acao):
    """Botões do celular. A Torre não fala nada: a confirmação aparece no terminal (no PC e no celular)."""
    rotulos = {"proxima": "próxima", "volta": "volta", "pausa": "pausa", "continua": "continua", "boa": "boa",
               "vol+": "volume +", "vol-": "volume −"}
    if acao.startswith("papo:"):  # página BATE-PAPO (/papo): escrever para a Torre, ou pedir a conversa por voz
        return comando_papo(acao[5:])
    if acao == "vscode":  # botão VS CODE do cockpit
        with TRAVA_CMD:
            feito = cmd_vscode(None) == "Abrindo o VS Code."
        return {"ok": feito, "linha": next((l for l in reversed(HUD["term"]) if l["cmd"] == "VS CODE"), None)}
    if acao.startswith("fone:"):  # página de configuração do fone (/fone)
        with TRAVA_CMD:
            try:
                feito = configurar_fone(acao)
            except ValueError:
                terminal("FONE", "erro", f"valor inválido: {acao[5:]}")
                feito = False
            except OSError as erro:
                terminal("FONE", "erro", f"não deu: {erro}")
                feito = False
        # a resposta é a última linha do FONE (outra linha, tipo "tocando agora", pode ter entrado no meio)
        return {"ok": feito, "linha": next((l for l in reversed(HUD["term"]) if l["cmd"] == "FONE"), None)}
    if acao.startswith("busca:"):  # painel BUSCAR MÚSICA (sem trava: só pesquisa, não mexe na música)
        texto = " ".join(acao[6:].split())
        if not texto:
            return {"ok": False, "resultados": []}
        try:
            achados = buscar_youtube(texto)
        except (OSError, subprocess.TimeoutExpired, ValueError) as erro:
            terminal("BUSCA", "erro", f"a busca falhou: {erro}")
            achados = []
        else:
            terminal("BUSCA", "ok" if achados else "erro",
                     f"{len(achados)} resultado{'s' if len(achados) > 1 else ''} para “{texto[:60]}” — escolha no celular" if achados
                     else f"nada encontrado para “{texto[:60]}”")
        return {"ok": bool(achados), "resultados": achados,
                "linha": next((l for l in reversed(HUD["term"]) if l["cmd"] == "BUSCA"), None)}
    tipo, _, vid = acao.partition(":")
    if tipo in ("agora", "fila", "salvar"):  # botões de cada resultado da busca
        cmd = {"agora": "TOCAR", "fila": "FILA", "salvar": "BOA"}[tipo]
        if vid not in ACHADOS:  # a Torre reiniciou depois da busca
            terminal(cmd, "erro", "essa lista de resultados é de antes da Torre reiniciar — busque de novo")
            return {"ok": False, "linha": HUD["term"][-1]}
        with TRAVA_CMD:
            if tipo == "salvar":
                guardar_boa(ACHADOS[vid]["titulo"], f"https://www.youtube.com/watch?v={vid}")
                feito = True
            else:
                feito = por_na_fila(vid, agora=tipo == "agora")
        return {"ok": feito, "linha": next((l for l in reversed(HUD["term"]) if l["cmd"] == cmd), None)}
    rotulo = rotulos.get(acao) or (f"modo {acao[5:]}" if acao.startswith("modo:") else None)
    if not rotulo:
        return {"ok": False}
    with TRAVA_CMD:
        terminal("CELULAR", "ouviu", f"botão “{rotulo}”")
        if acao in ("proxima", "volta", "pausa", "continua"):
            controle(acao)
        elif acao == "boa":
            salvar_boa()
        elif acao.startswith("modo:"):
            modo_musica({sem_acento(acao[5:])})
        else:
            mudar_volume(10 if acao == "vol+" else -10)
    return {"ok": True, "linha": HUD["term"][-1] if HUD["term"] else None}


def ligar_hud(abrir=True):
    """Serve o cockpit em http://127.0.0.1:8830 e atualiza clima/remada/e-mails de 20 em 20 min."""
    from functools import partial
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    no_wifi = CONF.get("celular_no_wifi", CONF.get("fone_no_wifi", True))
    preparar_celular()  # o PIN vale também para os botões no próprio PC

    class Pagina(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def local(self):
            return self.client_address[0] in ("127.0.0.1", "::1")

        def pin_ok(self, pin):
            ip, agora = self.client_address[0], time.time()
            erros, bloqueado = ERROS_PIN.get(ip, (0, 0))
            if agora < bloqueado:
                return False
            if pin and pin == CELULAR["pin"]:
                ERROS_PIN.pop(ip, None)
                CELULAR["visto"] = agora
                return True
            erros += 1
            ERROS_PIN[ip] = (erros, agora + 60 if erros >= 5 else 0)
            return False

        def responder_json(self, codigo, dados):
            corpo = json.dumps(dados, ensure_ascii=False).encode()
            self.send_response(codigo)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(corpo)

        def do_GET(self):
            caminho = self.path.partition("?")[0]
            if caminho == "/estado.json":
                if not self.local() and not self.pin_ok(self.headers.get("X-Pin", "")):
                    return self.responder_json(401, {"erro": "pin"})
                dados = {**HUD, "agora": time.time(), "modos": list(CONF.get("musica", {})),
                         "volume": VOLUME["original"] if VOLUME["original"] is not None else mpv("get_property", "volume")}
                dados["fone_prefs"] = {k: v for k, v in PREFS.items() if not k.startswith("ultimo")}
                dados["eq_modos"] = [{"id": k, "rotulo": v[0], "filtros": filtros_do_modo(k), "ideia": v[2]}
                                     for k, v in EQS.items()]
                dados["faixas_hz"] = FAIXAS_HZ
                if self.local():
                    dados["pin_local"] = CELULAR["pin"]
                if self.local() and no_wifi:  # o cockpit do PC mostra o endereço e o PIN
                    dados["celular"] = {"endereco": CELULAR["endereco"], "pin": CELULAR["pin"],
                                     "conectado": time.time() - CELULAR["visto"] < 5}
                return self.responder_json(200, dados)
            if caminho == "/som.json":  # o que está saindo no fone agora (medidor de dB e espectro da página /fone)
                if not self.local() and not self.pin_ok(self.headers.get("X-Pin", "")):
                    return self.responder_json(401, {"erro": "pin"})
                return self.responder_json(200, OUVIDO.ler())
            if caminho in ("/celular", "/celular/"):
                self.path = "/celular.html"
            elif caminho in ("/fone", "/fone/"):  # configurações do fone de ouvido
                self.path = "/fone.html"
            elif caminho in ("/papo", "/papo/"):  # bate-papo com a Torre (escrito, ou pedir a conversa por voz)
                self.path = "/papo.html"
            elif not self.local() and caminho not in ("/celular.html", "/fone.html", "/papo.html", "/eq.js"):  # de fora: só essas
                self.send_response(302)
                self.send_header("Location", "/celular")
                self.end_headers()
                return
            super().do_GET()

        def do_POST(self):
            if self.path.partition("?")[0] != "/comando":
                return self.responder_json(404, {"erro": "?"})
            try:
                corpo = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 16384)) or b"{}")
            except ValueError:
                return self.responder_json(400, {"erro": "json"})
            if not self.pin_ok(self.headers.get("X-Pin", "")):  # comando sempre pede PIN, até do próprio PC
                return self.responder_json(401, {"erro": "pin"})
            self.responder_json(200, comando_celular(str(corpo.get("acao", ""))))

    srv = ThreadingHTTPServer(("0.0.0.0" if no_wifi else "127.0.0.1", PORTA_HUD),
                              partial(Pagina, directory=str(AQUI / "hud")))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if no_wifi:
        terminal("CELULAR", "info", f"HUD do celular (mesmo Wi-Fi): {CELULAR['endereco']} · PIN {CELULAR['pin']}")

    def atualizar():
        while True:
            for campo, func in (("clima", dados_clima), ("remada", dados_remada), ("emails", contar_emails)):
                try:
                    HUD[campo], ATUALIZADO[campo] = func(), time.time()
                except Exception as erro:
                    print(f"   (HUD: erro em {campo}: {erro})", flush=True)
            time.sleep(20 * 60)
    threading.Thread(target=atualizar, daemon=True).start()

    def sistema():  # RAM e CPU de verdade (o PC é fraco: bom ficar de olho)
        nucleos = __import__("os").cpu_count() or 1
        while True:
            mem = dict(l.split(":", 1) for l in open("/proc/meminfo").read().splitlines() if ":" in l)
            total, livre = int(mem["MemTotal"].split()[0]), int(mem["MemAvailable"].split()[0])
            carga = float(open("/proc/loadavg").read().split()[0])
            HUD["sistema"] = {"ram": round((total - livre) / total * 100), "ram_livre_gb": round(livre / 1048576, 1),
                              "cpu": min(100, round(carga / nucleos * 100)), "carga": carga, "nucleos": nucleos}
            time.sleep(3)
    threading.Thread(target=sistema, daemon=True).start()
    threading.Thread(target=vigiar_musica, daemon=True).start()
    if abrir:
        janela = Path.home() / ".local" / "bin" / "abrir-janela"
        subprocess.Popen([str(janela) if janela.exists() else "xdg-open", f"http://127.0.0.1:{PORTA_HUD}/"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return srv


# ------------------------------------------------------------------ falar
PIPER = [str(MOD / "piper-bin" / "piper"), "--model", str(MOD / "voz" / "pt_BR-faber-medium.onnx")]


class Voz:
    """O Piper fica aberto o tempo todo: cada frase sai em ~0,1 s (abrir o Piper a cada frase custava ~0,6 s)."""

    def __init__(self):
        self.proc, self.pasta, self.trava = None, None, threading.Lock()

    def gerar(self, texto):
        with self.trava:
            if self.proc is None or self.proc.poll() is not None:
                if self.pasta is None:
                    self.pasta = tempfile.mkdtemp(prefix="torre-voz-")
                    atexit.register(shutil.rmtree, self.pasta, True)
                self.proc = subprocess.Popen(PIPER + ["--output_dir", self.pasta], stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                             text=True, encoding="utf-8", bufsize=1)
            self.proc.stdin.write(" ".join(texto.split()) + "\n")
            self.proc.stdin.flush()
            return self.proc.stdout.readline().strip()  # o Piper responde com o caminho do .wav pronto


VOZ = Voz()

# Música abaixa quando a Torre ouve o próprio nome (para entender melhor o pedido) e enquanto fala.
VOLUME = {"original": None, "ate": 0.0}  # ate: quando volta sozinho (0 = só quando mandarem)
TRAVA_VOL = threading.Lock()


def abaixar_volume(segundos=0):
    with TRAVA_VOL:
        if VOLUME["original"] is None:
            vol = mpv("get_property", "volume")
            if vol is None:
                return
            VOLUME["original"] = vol
            mpv("set_property", "volume", min(vol, PREFS["abaixar"]))
        VOLUME["ate"] = time.time() + segundos if segundos else 0.0


def restaurar_volume():
    with TRAVA_VOL:
        if VOLUME["original"] is not None:
            mpv("set_property", "volume", VOLUME["original"])
        VOLUME["original"], VOLUME["ate"] = None, 0.0


def mudar_volume(delta):
    """Volume da música (botões do celular, "Torre, aumenta/abaixa"). Se ela estiver abaixada porque a Torre está
    falando, muda o volume para quando ela voltar. Devolve o volume novo (ou None se nada toca)."""
    with TRAVA_VOL:
        if VOLUME["original"] is not None:
            novo = VOLUME["original"] = max(0, min(100, VOLUME["original"] + delta))
        else:
            atual = mpv("get_property", "volume")
            if atual is None:
                terminal("VOLUME", "erro", "não tem nada tocando")
                return None
            novo = max(0, min(100, atual + delta))
            mpv("set_property", "volume", novo)
    terminal("VOLUME", "ok", f"volume da música em {round(novo)}%")
    return round(novo)


def falar(texto, manter_baixo=False):
    print(f"🗣️  {texto}", flush=True)
    hud(estado="falando", falou=texto)
    if SO_TEXTO:
        return
    abaixar_volume()
    try:
        wav = None
        try:
            wav = VOZ.gerar(texto)
        except OSError:
            pass
        if not wav or not Path(wav).exists():  # Piper caiu: gera do jeito antigo
            wav = tempfile.mktemp(suffix=".wav")
            subprocess.run(PIPER + ["--output_file", wav], input=texto.encode(), capture_output=True)
        subprocess.run(["pw-play", f"--volume={PREFS['voz'] / 100:.2f}", wav], capture_output=True)
        Path(wav).unlink(missing_ok=True)
    finally:
        if manter_baixo:
            VOLUME["ate"] = time.time() + 8
        else:
            restaurar_volume()
    hud(estado="escutando")


# ------------------------------------------------------------- consultas
def baixar_json(url):
    with urllib.request.urlopen(url, timeout=20) as r:
        return json.load(r)


def num(x):
    """1.5 -> '1 vírgula 5' fica estranho na voz; a voz lê '1,5' bem."""
    return f"{x:.1f}".replace(".", ",").replace(",0", "")


def dados_clima():
    c = CONF["cidade"]
    d = baixar_json("https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
                    "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code"
                    "&current=temperature_2m,relative_humidity_2m,wind_speed_10m&wind_speed_unit=kn"
                    "&timezone=America/Sao_Paulo&forecast_days=1".format(**c))
    dia = d["daily"]
    return {"cidade": c["nome"], "agora": round(d["current"]["temperature_2m"]),
            "umidade": d["current"]["relative_humidity_2m"], "vento": round(d["current"]["wind_speed_10m"]),
            "min": round(dia["temperature_2m_min"][0]), "max": round(dia["temperature_2m_max"][0]),
            "chuva": dia["precipitation_probability_max"][0],
            "ceu": TEMPO.get(dia["weather_code"][0], "tempo variável")}


def clima():
    d = fresco("clima", dados_clima)
    frase = (f"Em {d['cidade']}, agora faz {d['agora']} graus. Hoje, {d['ceu']}, mínima de "
             f"{d['min']} e máxima de {d['max']} graus")
    return frase + (f", com {d['chuva']}% de chance de chuva." if d["chuva"] >= 20 else ", sem chuva prevista.")


def dados_remada():
    r = CONF["remada"]
    q = "latitude={lat}&longitude={lon}&timezone=America/Sao_Paulo&forecast_days=1".format(**r)
    mar = baixar_json(f"https://marine-api.open-meteo.com/v1/marine?{q}&hourly=wave_height,wave_period")["hourly"]
    ar = baixar_json(f"https://api.open-meteo.com/v1/forecast?{q}"
                     "&hourly=wind_speed_10m,wind_gusts_10m,wind_direction_10m&wind_speed_unit=kn")["hourly"]
    ini, fim = r["janela"]
    horas = range(ini, fim + 1)
    vento = max(ar["wind_speed_10m"][h] for h in horas)
    rajada = max(ar["wind_gusts_10m"][h] for h in horas)
    onda = max(mar["wave_height"][h] for h in horas if mar["wave_height"][h] is not None)

    def cabe(lim):
        return vento <= lim["vento_kn"] and rajada <= lim["rajada_kn"] and onda <= lim["onda_m"]
    nota = "boa" if cabe(r["boa"]) else "media" if cabe(r["mais_ou_menos"]) else "ruim"
    return {"pico": r["pico"], "janela": [ini, fim], "nota": nota, "vento": round(vento), "rajada": round(rajada),
            "onda": round(onda, 1), "periodo": round(mar["wave_period"][ini] or 0),
            "direcao_graus": ar["wind_direction_10m"][ini],
            "direcao": DIRECOES[round(ar["wind_direction_10m"][ini] / 45) % 8],
            "melhor_hora": min(range(5, 19), key=lambda h: (ar["wind_gusts_10m"][h], h)),
            "limites": {"boa": r["boa"], "media": r["mais_ou_menos"]},
            # série do dia (5h–20h) para o gráfico do HUD
            "horas": list(range(5, 21)), "serie_vento": [round(ar["wind_speed_10m"][h]) for h in range(5, 21)],
            "serie_rajada": [round(ar["wind_gusts_10m"][h]) for h in range(5, 21)],
            "serie_onda": [mar["wave_height"][h] for h in range(5, 21)]}


def remada():
    d = fresco("remada", dados_remada)
    nota = {"boa": "boa pra remar", "media": "mais ou menos pra remar", "ruim": "ruim pra remar"}[d["nota"]]
    return (f"Remada em {d['pico']}, das {d['janela'][0]} às {d['janela'][1]}: {nota}. Vento de {d['direcao']} até "
            f"{d['vento']} nós, rajadas de {d['rajada']}, ondas de {num(d['onda'])} metro{'s' if d['onda'] >= 2 else ''} "
            f"com período de {d['periodo']} segundos. O vento mais calmo do dia é por volta das {d['melhor_hora']} horas.")


def decodificar(valor):
    partes = email.header.decode_header(valor or "")
    return "".join(p.decode(c or "utf-8", "replace") if isinstance(p, bytes) else p for p, c in partes).strip()


def emails():
    e = CONF["email"]
    if not e["usuario"] or not e["senha_de_app"]:
        return "O e-mail ainda não está configurado. Preencha usuário e senha de app no arquivo config ponto json."
    with imaplib.IMAP4_SSL(e["servidor"]) as cx:
        cx.login(e["usuario"], e["senha_de_app"])
        cx.select("INBOX", readonly=True)  # só lê: não marca nada como lido
        _, ids = cx.search(None, "UNSEEN")
        ids = ids[0].split()
        if not ids:
            return "Nenhum e-mail novo."
        frases = [f"Você tem {len(ids)} e-mail{'s' if len(ids) > 1 else ''} não lido{'s' if len(ids) > 1 else ''}."]
        for i in reversed(ids[-e["ler_ate"]:]):
            _, dados = cx.fetch(i, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
            msg = email.message_from_bytes(dados[0][1])
            nome, end = email.utils.parseaddr(decodificar(msg["From"]))
            frases.append(f"De {nome or end.split('@')[0]}: {decodificar(msg['Subject']) or 'sem assunto'}.")
        return " ".join(frases)


def contar_emails():
    e = CONF["email"]
    if not e["usuario"] or not e["senha_de_app"]:
        return None
    with imaplib.IMAP4_SSL(e["servidor"]) as cx:
        cx.login(e["usuario"], e["senha_de_app"])
        cx.select("INBOX", readonly=True)
        _, ids = cx.search(None, "UNSEEN")
        return len(ids[0].split())


# ------------------------------------------------------------ envio de e-mail (conta da própria Torre)
# A Torre manda pela conta DELA (config.json → envio) para a SUA (envio → para), com cara de e-mail profissional:
# "Olá, Eduardo," + o que ela lhe enviou + assinatura. Vai em duas versões: HTML (bonita) e texto puro (reserva).
TRAVA_ENVIO = threading.Lock()


def chamar_de():
    return (CONF.get("envio", {}).get("chamar_de") or "").strip()


def montar_email(assunto, abertura, blocos, resumo=""):
    """blocos = [(título, texto, cor da borda), …]. Devolve a mensagem pronta (sem remetente/destinatário)."""
    nome, agora = chamar_de(), datetime.now()
    saudacao = f"Olá, {nome}," if nome else "Olá,"
    quando = f"{agora:%d/%m/%Y}, às {agora:%H:%M}"
    rodape = (f"Mensagem automática enviada a seu pedido em {quando}. Esta caixa não é lida: "
              "para falar com a Torre, use o bate-papo ou a voz.")
    cidade = CONF.get("cidade", {}).get("nome", "")
    cargo = "Assistente pessoal" + (f" · {cidade}" if cidade else "")

    texto = [saudacao, "", abertura, ""]
    for titulo, corpo, _ in blocos:
        texto += [titulo.upper(), corpo, ""]
    texto += ["Atenciosamente,", "Torre", cargo, "", "—", rodape]

    def paragrafos(t):
        return "<br>".join(html.escape(t).splitlines())

    partes = "".join(
        f'<tr><td style="padding:0 32px 18px;">'
        f'<div style="font:bold 11px/1.2 Arial,Helvetica,sans-serif;letter-spacing:1.6px;color:#6b7464;'
        f'text-transform:uppercase;margin:0 0 7px;">{html.escape(titulo)}</div>'
        f'<div style="border-left:3px solid {cor};background:#f6f7f3;padding:12px 16px;'
        f'font:15px/1.6 Arial,Helvetica,sans-serif;color:#22261f;">{paragrafos(corpo)}</div></td></tr>'
        for titulo, corpo, cor in blocos)
    pagina = f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(assunto)}</title></head>
<body style="margin:0;padding:0;background:#eceee8;">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{html.escape(resumo or abertura)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#eceee8;">
<tr><td align="center" style="padding:28px 12px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
       style="max-width:580px;background:#ffffff;border:1px solid #d8dcd1;border-collapse:collapse;">
<tr><td style="background:#11281b;padding:20px 32px;">
  <span style="font:bold 14px/1 'Courier New',Courier,monospace;letter-spacing:7px;color:#9be37f;">TORRE</span>
  <span style="font:12px/1 Arial,Helvetica,sans-serif;letter-spacing:1px;color:#8ea889;padding-left:12px;">assistente pessoal</span>
</td></tr>
<tr><td style="height:3px;line-height:3px;font-size:0;background:#e0a12b;">&nbsp;</td></tr>
<tr><td style="padding:30px 32px 6px;font:15px/1.6 Arial,Helvetica,sans-serif;color:#22261f;">
  <p style="margin:0 0 14px;">{html.escape(saudacao)}</p>
  <p style="margin:0 0 22px;">{paragrafos(abertura)}</p>
</td></tr>
{partes}
<tr><td style="padding:10px 32px 30px;font:15px/1.6 Arial,Helvetica,sans-serif;color:#22261f;">
  Atenciosamente,<br><b>Torre</b><br><span style="font-size:13px;color:#6b7464;">{html.escape(cargo)}</span>
</td></tr>
<tr><td style="padding:16px 32px 22px;border-top:1px solid #e4e7df;font:12px/1.5 Arial,Helvetica,sans-serif;color:#8a9184;">
  {html.escape(rodape)}
</td></tr>
</table></td></tr></table></body></html>"""

    msg = email.message.EmailMessage()
    msg["Subject"] = assunto
    msg.set_content("\n".join(texto))
    msg.add_alternative(pagina, subtype="html")
    return msg


def mandar_email(msg):
    """Manda pela conta da Torre. Devolve (deu certo?, explicação curta para o terminal)."""
    e = CONF.get("envio", {})
    usuario = e.get("usuario", "").strip()
    senha = e.get("senha_de_app", "").replace(" ", "").strip()
    para = e.get("para", "").strip()
    if not (usuario and senha and para):
        return False, "falta configurar o envio: config.json → envio (usuario, senha_de_app, para)"
    msg["From"] = email.utils.formataddr(("Torre", usuario))
    msg["To"] = para
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid(domain=usuario.rpartition("@")[2] or None)
    try:
        with TRAVA_ENVIO, smtplib.SMTP(e.get("servidor") or "smtp.gmail.com", 587, timeout=25) as s:
            s.starttls(context=ssl.create_default_context())
            s.ehlo()
            # só PLAIN: se a senha estiver errada o Gmail responde 535 (com login() ele desliga e a causa some)
            s.user, s.password = usuario, senha
            s.auth("PLAIN", s.auth_plain)
            s.send_message(msg)
    except smtplib.SMTPAuthenticationError:
        return False, "o Gmail recusou o login da Torre: confira envio → usuario e senha_de_app no config.json"
    except smtplib.SMTPRecipientsRefused:
        return False, f"o Gmail recusou o destinatário “{para}” (config.json → envio → para)"
    except (OSError, smtplib.SMTPException) as erro:
        return False, f"não consegui mandar o e-mail ({erro.__class__.__name__}) — sem internet?"
    return True, f"e-mail “{msg['Subject']}” enviado para {para}"


def email_da_resposta(i):
    """O e-mail de uma resposta da conversa (índice em PAPO), com a pergunta que veio logo antes."""
    with TRAVA_PAPO:
        if not 0 <= i < len(PAPO) or PAPO[i]["de"] != "torre" or PAPO[i].get("erro"):
            raise IndexError(i)
        resposta, perguntas = PAPO[i], []
        for m in reversed(PAPO[:i]):
            if m["de"] != "voce":
                break
            perguntas.insert(0, m)
    pergunta = "\n".join(m["texto"] for m in perguntas)
    dia, _, hora_ = resposta["hora"].partition(" ")
    onde = "na nossa conversa por voz" if resposta["via"] == "voz" else "no bate-papo"
    curta = " ".join(pergunta.split())
    curta = curta if len(curta) <= 60 else curta[:60].rsplit(" ", 1)[0] + "…"
    blocos = ([(f"Sua pergunta · {resposta['hora']}", pergunta, "#e0a12b")] if pergunta else []) + [
        ("Resposta da Torre", resposta["texto"], "#3d8b37")]
    if resposta.get("fontes"):
        blocos.append(("Fontes consultadas", "\n".join(resposta["fontes"]), "#c9cec2"))
    return montar_email(f"Torre · {curta}" if curta else "Torre · resposta da conversa",
                        f"A Torre lhe enviou a resposta que deu {onde} em {dia}, às {hora_}.",
                        blocos, resumo=resposta["texto"][:140])


def mandar_resposta(i):
    """Manda por e-mail a resposta i da conversa e marca a hora no bate-papo. Devolve True/False."""
    try:
        msg = email_da_resposta(i)
    except IndexError:
        terminal("E-MAIL", "erro", "essa mensagem não pode ser mandada (não é uma resposta da Torre)")
        return False
    terminal("E-MAIL", "info", "mandando a resposta para o seu e-mail…")
    ok, explicacao = mandar_email(msg)
    terminal("E-MAIL", "ok" if ok else "erro", explicacao)
    if ok:
        with TRAVA_PAPO:
            if i < len(PAPO):
                PAPO[i]["email"] = datetime.now().strftime("%H:%M")
            try:
                PAPO_ARQ.write_text(json.dumps(PAPO, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
    return ok


def email_de_teste():
    return montar_email(
        "Torre · teste de envio",
        "A Torre lhe enviou este e-mail de teste para confirmar que o envio está configurado e funcionando.",
        [("O que a Torre pode lhe enviar",
          "• Respostas do bate-papo: botão ✉ MANDAR POR E-MAIL, embaixo de cada resposta.\n"
          "• A última resposta, por voz: diga “Torre, manda por e-mail”.", "#3d8b37")],
        resumo="O envio de e-mails da Torre está funcionando.")


def hora():
    agora = datetime.now()
    return f"São {agora.hour} horas e {agora.minute} minutos."


def data_hoje():
    d = date.today()
    return f"Hoje é {DIAS[d.weekday()]}, {d.day} de {MESES[d.month - 1]}."


def seguro(func):
    try:
        return func()
    except Exception as erro:  # sem internet, servidor fora etc.: avisa e segue
        print(f"   (erro em {func.__name__}: {erro})", flush=True)
        nomes = {"clima": "o clima", "remada": "as condições de remada", "emails": "os e-mails"}
        return f"Não consegui ver {nomes.get(func.__name__, 'isso')} agora."


def bom_dia():
    saudacao = "Bom dia" if datetime.now().hour < 12 else "Boa tarde" if datetime.now().hour < 18 else "Boa noite"
    partes = [f"{saudacao}! {data_hoje()}", seguro(clima), seguro(remada), seguro(emails)]
    return " ".join(partes)


# --------------------------------------------------------------- música
# Toca pelo mpv (só o áudio do YouTube, via yt-dlp): mais leve que o navegador e aceita próxima/volta.
SOQUETE = AQUI / ".mpv.sock"
BOAS = AQUI / "musica" / "boas.json"
# O mpv escreve aqui só as linhas de erro (arquivo pequeno). Quando o yt-dlp falha, a Torre se atualiza sozinha.
ERROS_MPV = AQUI / ".mpv-erros.log"
MUSICA = {"link": None, "lido": None, "atualizando": False, "ultima_atualizacao": 0.0}
# Vídeo fora do ar, privado, de membros ou com idade: atualizar o yt-dlp não resolve, então só avisa.
SEM_JEITO = re.compile(r"unavailable|private video|has been removed|copyright|members|confirm your age|"
                       r"age.restricted|indispon", re.I)


def mpv(*comando):
    """Manda um comando ao mpv que está tocando; devolve o 'data' da resposta (ou None se não houver mpv)."""
    return (_mpv(comando) or {}).get("data")


def mpv_ok(*comando):
    """Como mpv(), mas diz se o comando deu certo."""
    return (_mpv(comando) or {}).get("error") == "success"


def _mpv(comando):
    import socket
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(2)
            s.connect(str(SOQUETE))
            s.sendall((json.dumps({"command": list(comando)}) + "\n").encode())
            resposta = b""
            while not resposta.endswith(b"\n"):
                resposta += s.recv(65536)
        for linha in resposta.decode().splitlines():
            msg = json.loads(linha)
            if "error" in msg:
                return msg
    except OSError:
        return None


def tocando():
    return mpv("get_property", "idle-active") is False


def abrir_mpv(link):
    """Abre o mpv (só o áudio) tocando o link; os comandos chegam pelo soquete .mpv.sock."""
    SOQUETE.unlink(missing_ok=True)
    MUSICA["lido"] = 0  # o mpv novo começa o arquivo de erros do zero
    with ERROS_MPV.open("w") as erros:  # --quiet + só erros: nada de barra de status, arquivo fica pequeno
        subprocess.Popen(["mpv", "--no-video", "--no-input-terminal", "--quiet", "--msg-level=all=error",
                          "--idle=yes", "--volume=70", f"--input-ipc-server={SOQUETE}",
                          f"--script-opts=ytdl_hook-ytdl_path={MOD / 'yt-dlp'}",
                          "--ytdl-raw-options=js-runtimes=node",
                          *([f"--af={filtro_eq()}"] if filtro_eq() else []), link],
                         stdin=subprocess.DEVNULL, stdout=erros, stderr=subprocess.DEVNULL, start_new_session=True)


def modo_musica(palavras):
    modos = CONF.get("musica", {})
    if not modos:
        terminal("MODO", "erro", "nenhum modo de música no config.json")
        return "Nenhum modo de música configurado."
    nome = next((m for m in modos if sem_acento(m) in palavras), next(iter(modos)))
    link = modos[nome]["link"]
    if link == "boas":
        boas = json.loads(BOAS.read_text()) if BOAS.exists() else []
        if not boas:
            terminal("MODO BOAS", "erro", "sua playlist pessoal ainda está vazia — diga “Torre, boa” numa música")
            return "Você ainda não salvou nenhuma. Quando gostar de uma música, diga: Torre, boa."
        lista = BOAS.with_suffix(".m3u")
        lista.write_text("#EXTM3U\n" + "".join(f"#EXTINF:-1,{b['titulo']}\n{b['link']}\n" for b in boas))
        link = str(lista)
    MUSICA["link"] = link  # para tentar de novo depois de atualizar o yt-dlp
    if mpv("get_property", "pid") is not None:  # o mpv já está aberto: só troca a lista
        mpv("loadfile", link, "replace")
        mpv("set_property", "pause", False)
    else:
        abrir_mpv(link)
    terminal(f"MODO {nome}", "ok", f"comando efetuado — carregando “{modos[nome]['titulo']}” (o YouTube leva uns segundos)")
    return f"Modo {nome} ligado."


def controle(acao):
    """Pausa / continua / próxima / volta. Devolve a confirmação falada (curta) e escreve o detalhe no terminal."""
    cmd = {"pausa": "PAUSA", "continua": "CONTINUA", "proxima": "PRÓXIMA", "volta": "VOLTA"}[acao]
    if not tocando():
        terminal(cmd, "erro", "não tem nada tocando — diga “Torre, modo rock”")
        return "Não tem nada tocando."
    pos, total = mpv("get_property", "playlist-pos") or 0, mpv("get_property", "playlist-count") or 0
    if acao == "pausa":
        mpv("set_property", "pause", True)
        terminal(cmd, "ok", "comando efetuado — música pausada (diga “continua” pra voltar)")
        return "Pausado."
    if acao == "continua":
        mpv("set_property", "pause", False)
        terminal(cmd, "ok", "comando efetuado — a música voltou a tocar")
        return "Continuando."
    if acao == "proxima":
        if pos >= total - 1:
            terminal(cmd, "erro", f"essa já é a última da lista ({pos + 1}/{total})")
            return "Essa já é a última da lista."
        mpv("playlist-next")
        mpv("set_property", "pause", False)
        terminal(cmd, "ok", f"comando efetuado — seguimos para a próxima ({pos + 2}/{total})")
        return "Próxima."
    if pos <= 0:
        terminal(cmd, "erro", "essa já é a primeira da lista")
        return "Essa já é a primeira."
    mpv("playlist-prev")
    mpv("set_property", "pause", False)
    terminal(cmd, "ok", f"comando efetuado — voltamos para a anterior ({pos}/{total})")
    return "Voltando."


def salvar_boa(palavras=()):
    """'Torre, boa': guarda a música que está tocando na playlist pessoal (Boas da Torre, musica/boas.json)."""
    titulo, link = mpv("get_property", "media-title"), mpv("get_property", "path")
    if not tocando() or not link:
        terminal("BOA", "erro", "não tem música tocando pra salvar")
        return "Não tem música tocando para salvar."
    return guardar_boa(titulo, link)


def guardar_boa(titulo, link):
    """Põe a música em musica/boas.json, se ainda não estiver. Serve à voz ("Torre, boa") e à busca do celular."""
    BOAS.parent.mkdir(exist_ok=True)
    boas = json.loads(BOAS.read_text()) if BOAS.exists() else []
    if any(b["link"] == link for b in boas):
        terminal("BOA", "info", f"“{titulo}” já estava na sua playlist pessoal "
                               f"({len(boas)} música{'s' if len(boas) > 1 else ''})")
        return "Essa já está na sua playlist."
    boas.append({"titulo": titulo, "link": link, "salva_em": datetime.now().strftime("%d/%m/%Y %H:%M")})
    BOAS.write_text(json.dumps(boas, ensure_ascii=False, indent=1))
    terminal("BOA", "ok", f"comando reconhecido — adicionamos “{titulo}” à sua playlist pessoal separada "
                          f"(Boas da Torre · {len(boas)} música{'s' if len(boas) > 1 else ''} · “Torre, modo boas” toca)")
    return "Boa! Salvei na sua playlist."


# Busca do celular (painel BUSCAR MÚSICA): o celular manda um nome ou um link do YouTube; o yt-dlp pesquisa sem
# baixar nada (~2 s) e devolve 8 vídeos. Os botões mandam só o id do vídeo: o título vem daqui, não do celular.
ACHADOS = {}  # id do vídeo -> {"id", "titulo", "canal", "duracao"} (das buscas desde que a Torre ligou)
PEDIDAS = set()  # links que entraram pela busca: a próxima pedida vai depois delas (a fila respeita a ordem)
LINK_YT = re.compile(r"(?:youtube\.com/(?:watch\?(?:\S*&)?v=|shorts/|live/)|youtu\.be/)([\w-]{11})")


def buscar_youtube(texto):
    """Pesquisa no YouTube. Devolve até 8 [{id, titulo, canal, duracao}] e guarda em ACHADOS."""
    texto = " ".join(texto.split())[:120]
    link = LINK_YT.search(texto)
    if link:  # link colado (app do YouTube: compartilhar → copiar link): título pelo oEmbed, que não pede chave
        vid = link.group(1)
        try:
            with urllib.request.urlopen(f"https://www.youtube.com/oembed?format=json&url=https://youtu.be/{vid}",
                                        timeout=8) as r:
                dados = json.load(r)
            achados = [{"id": vid, "titulo": dados.get("title") or vid, "canal": dados.get("author_name") or "",
                        "duracao": None}]
        except (OSError, ValueError):
            achados = [{"id": vid, "titulo": f"vídeo {vid}", "canal": "link colado", "duracao": None}]
    else:
        r = subprocess.run([str(MOD / "yt-dlp"), "--flat-playlist", "-J", "--no-warnings", "--", f"ytsearch8:{texto}"],
                           capture_output=True, text=True, timeout=40)
        if r.returncode:
            raise OSError((r.stderr.strip().splitlines() or ["o yt-dlp não respondeu"])[-1][:120])
        achados = [{"id": e["id"], "titulo": e.get("title") or e["id"],
                    "canal": e.get("channel") or e.get("uploader") or "", "duracao": e.get("duration")}
                   for e in json.loads(r.stdout).get("entries") or [] if re.fullmatch(r"[\w-]{11}", e.get("id") or "")]
    if len(ACHADOS) > 300:
        ACHADOS.clear()
    ACHADOS.update({a["id"]: a for a in achados})
    return achados


def por_na_fila(vid, agora=False):
    """▶ toca já; + FILA toca depois desta, e depois das que você já tinha pedido (na ordem em que pediu)."""
    titulo, link = ACHADOS[vid]["titulo"], f"https://www.youtube.com/watch?v={vid}"
    cmd = "TOCAR" if agora else "FILA"
    PEDIDAS.add(link)
    if mpv("get_property", "pid") is None:  # nada aberto: abre o player com ela
        MUSICA["link"] = link
        abrir_mpv(link)
        terminal(cmd, "ok", f"“{titulo}” — abrindo o player (o YouTube leva uns segundos)")
        return True
    if not tocando():  # player aberto, mas a lista acabou
        mpv("loadfile", link, "append-play")
        mpv("set_property", "pause", False)
        terminal(cmd, "ok", f"“{titulo}” — tocando já (o YouTube leva uns segundos)")
        return True
    pos, lista = mpv("get_property", "playlist-pos") or 0, mpv("get_property", "playlist") or []
    i = pos + 1
    while not agora and i < len(lista) and lista[i].get("filename") in PEDIDAS:
        i += 1
    if not mpv_ok("loadfile", link, "insert-at", i):
        terminal(cmd, "erro", f"o player não aceitou “{titulo}”")
        return False
    if agora:
        mpv("playlist-play-index", i)
        mpv("set_property", "pause", False)
        terminal(cmd, "ok", f"“{titulo}” — tocando já; depois a lista continua de onde estava")
    else:
        n = i - pos
        terminal(cmd, "ok", f"“{titulo}” — toca " + ("logo depois desta" if n == 1 else f"daqui a {n} músicas"))
    return True


def musica_atual():
    """Texto para o cockpit: título e se está pausado."""
    if not tocando():
        return ""
    titulo = mpv("get_property", "media-title") or ""
    return ("⏸ " if mpv("get_property", "pause") else "") + titulo


def vigiar_musica():
    """De segundo em segundo: atualiza a música no cockpit e avisa no terminal quando começa outra."""
    anterior = visto = ""
    while True:
        HUD["musica"] = atual = musica_atual()
        titulo = atual.removeprefix("⏸ ")
        # enquanto carrega, o mpv mostra o nome do arquivo/link: só avisa quando o título firmou (2 leituras iguais)
        carregando = titulo.startswith(("http", "watch?v=", "ytdl:")) or titulo.endswith(".m3u") or "youtube.com" in titulo
        if titulo and titulo == visto and titulo != anterior and not carregando:
            terminal("MÚSICA", "musica", f"tocando agora: {titulo}")
            anterior = titulo
        visto = titulo
        checar_falha_musica()
        time.sleep(1)


def checar_falha_musica():
    """Lê as linhas novas de erro do mpv. Se o yt-dlp falhou (o YouTube muda e ele fica velho), atualiza sozinho."""
    try:
        tamanho = ERROS_MPV.stat().st_size
    except OSError:
        return
    if MUSICA["lido"] is None or tamanho < MUSICA["lido"]:  # Torre acabou de abrir (erros antigos não contam)
        MUSICA["lido"] = tamanho
    if tamanho == MUSICA["lido"]:
        return
    with ERROS_MPV.open(encoding="utf-8", errors="replace") as f:
        f.seek(MUSICA["lido"])
        novo = f.read()
        MUSICA["lido"] = f.tell()
    erros = re.findall(r"\[ytdl_hook\] ERROR: (.*)", novo)
    if not erros and "youtube-dl failed" not in novo:
        return
    motivo = re.sub(r"^\[\w+\] [\w-]+: ", "", erros[0]) if erros else "o yt-dlp não conseguiu abrir o link"
    if SEM_JEITO.search(motivo):
        terminal("MÚSICA", "erro", f"o YouTube não deixou tocar essa: {motivo[:90]}")
        return
    if MUSICA["atualizando"]:
        return
    if time.time() - MUSICA["ultima_atualizacao"] < 6 * 3600:
        terminal("YT-DLP", "erro", f"falhou de novo ({motivo[:70]}); já atualizei há pouco, o problema deve ser outro")
        return
    MUSICA["atualizando"] = True
    threading.Thread(target=atualizar_ytdlp, args=(motivo,), daemon=True).start()


def atualizar_ytdlp(motivo):
    """yt-dlp -U (baixa a versão nova do GitHub, ~3 MB). Se atualizou, toca a mesma lista de novo."""
    try:
        terminal("YT-DLP", "info", f"a música falhou ({motivo[:70]}) — atualizando o yt-dlp…")
        try:
            r = subprocess.run([str(MOD / "yt-dlp"), "-U"], capture_output=True, text=True, timeout=180)
            saida = r.stdout + r.stderr
        except (OSError, subprocess.TimeoutExpired) as erro:
            terminal("YT-DLP", "erro", f"não consegui atualizar ({erro.__class__.__name__})")
            return
        MUSICA["ultima_atualizacao"] = time.time()
        nova = re.search(r"Updated yt-dlp to \S*?([\d.]{8,})", saida)
        if nova:
            terminal("YT-DLP", "ok", f"yt-dlp atualizado para {nova.group(1)} — tentando a música de novo")
            if MUSICA["link"] and mpv("get_property", "pid") is not None:
                mpv("loadfile", MUSICA["link"], "replace")
                mpv("set_property", "pause", False)
            AVISOS.append("A música tinha falhado. Atualizei o programa do YouTube e tentei de novo.")
        elif "up to date" in saida:
            terminal("YT-DLP", "erro", "o yt-dlp já está na versão mais nova — o problema é outro (link, internet "
                                       "ou o YouTube bloqueando)")
        else:
            ultima = saida.strip().splitlines()[-1] if saida.strip() else "sem resposta"
            terminal("YT-DLP", "erro", f"a atualização não deu certo: {ultima[:100]}")
    finally:
        MUSICA["atualizando"] = False


# ----------------------------------------------------------------- fone
# O fone de ouvido (Bluetooth): bateria pelo BlueZ, volume/codec pelo PipeWire. Vai para o painel FONE do cockpit.
AVISOS = []  # frases que a Torre fala sozinha quando estiver livre (ex.: bateria do fone acabando)
# Curva de volume medida de cada fone (endereço -> {"db": dB por nível, ...}). O volume do fone quem aplica é o
# próprio fone, com a curva dele: o PC só manda um degrau AVRCP de 0 a 127. O Philco tem 17 níveis
# (nível = (degrau + 1) // 8), ~3 dB cada; medido com o microfone do notebook em 15/12 (ver LEIA-ME).
CURVAS = AQUI / "fone-curvas.json"


def curva_do_fone(endereco):
    try:
        return json.loads(CURVAS.read_text()).get(endereco)
    except (OSError, ValueError):
        return None


def degrau_avrcp(endereco):
    """Volume que o PC mandou ao fone pelo Bluetooth (0–127). O wpctl só mostra 2 casas e erra o degrau nas bordas."""
    dev = "dev_" + endereco.replace(":", "_")
    caminho = re.search(rf"^(/org/bluez/hci\d/{dev}/sep\d+/fd\d+)$",
                        _rodar("busctl", "--system", "tree", "--list", "org.bluez"), re.M)
    if caminho:
        v = re.match(r"q (\d+)", _rodar("busctl", "--system", "get-property", "org.bluez", caminho.group(1),
                                        "org.bluez.MediaTransport1", "Volume"))
        return int(v.group(1)) if v else None
    return None


def _rodar(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def dados_fone():
    """Saída de som atual. 'bluetooth': True quando é o fone; 'bateria' em % se o fone informa."""
    info = dict(re.findall(r'^\s*\*?\s*([\w.]+) = "(.*)"$', _rodar("wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"), re.M))
    vol = _rodar("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@")
    v = re.search(r"Volume: ([\d.]+)", vol)
    d = {"saida": info.get("node.description", "?"), "bluetooth": "api.bluez5.address" in info,
         "volume": round(float(v.group(1)) * 100) if v else None, "mudo": "MUTED" in vol,
         "codec": info.get("api.bluez5.codec", "").upper(),
         "perfil": {"a2dp-sink": "A2DP · alta qualidade", "headset-head-unit": "HFP · modo ligação"}.get(
             info.get("api.bluez5.profile", ""), info.get("api.bluez5.profile", "")),
         "bateria": None, "endereco": info.get("api.bluez5.address", ""), "dispositivo": info.get("device.id", ""),
         "perfis": [], "ultimo": ""}
    if d["bluetooth"]:
        d["perfis"] = perfis_do_fone(d["dispositivo"])
        d["avrcp"], d["curva"] = degrau_avrcp(d["endereco"]), curva_do_fone(d["endereco"])
        if (PREFS["ultimo_fone"], PREFS["ultimo_nome"]) != (d["endereco"], d["saida"]):
            PREFS["ultimo_fone"], PREFS["ultimo_nome"] = d["endereco"], d["saida"]
            salvar_prefs()
        dev = "dev_" + info["api.bluez5.address"].replace(":", "_")
        for adaptador in ("hci0", "hci1"):
            b = re.search(r"byte (0x[0-9a-fA-F]+|\d+)", _rodar(
                "gdbus", "call", "--system", "--dest", "org.bluez", "--object-path", f"/org/bluez/{adaptador}/{dev}",
                "--method", "org.freedesktop.DBus.Properties.Get", "org.bluez.Battery1", "Percentage"))
            if b:
                d["bateria"] = int(b.group(1), 0)
                break
    d["ultimo"] = PREFS["ultimo_nome"]  # para o botão "conectar" quando o fone está desligado
    return d


def vigiar_fone():
    """De 4 em 4 s: painel FONE. Se o fone desconecta, pausa a música (para não sair no alto-falante);
    bateria em 15% e 5%: aviso no terminal e falado (no próprio fone)."""
    anterior, avisado = "?", set()
    while True:
        try:
            d = dados_fone()
        except Exception as erro:
            print(f"   (fone: {erro})", flush=True)
            d = None
        if d:
            HUD["fone"] = d
            nome, bat = (d["saida"] if d["bluetooth"] else None), d["bateria"]
            txt_bat = f" · bateria {bat}%" if bat is not None else ""
            if anterior == "?":
                if nome:
                    terminal("FONE", "info", f"{nome}{txt_bat} · volume {d['volume']}% · {d['codec'] or '—'}")
            elif nome != anterior:
                if nome:
                    terminal("FONE", "ok", f"conectado — {nome}{txt_bat}")
                    avisado.clear()
                else:
                    pausou = PREFS["pausar_ao_desconectar"] and tocando() and not mpv("get_property", "pause")
                    if pausou:
                        mpv("set_property", "pause", True)
                    terminal("FONE", "erro", f"desconectado — som foi para {d['saida']}"
                                             + (" · pausei a música (diga “continua”)" if pausou else ""))
            anterior = nome
            if nome and bat is not None and PREFS["aviso_bateria"]:
                if bat > 20:
                    avisado.clear()
                for limite in (5, 15):
                    if bat <= limite and limite not in avisado:
                        avisado.update(l for l in (5, 15) if l >= limite)
                        terminal("FONE", "erro", f"bateria do fone em {bat}% — hora de carregar")
                        AVISOS.append(f"Atenção: bateria do fone em {bat} por cento.")
                        break
        time.sleep(4)


def cmd_fone(p):
    d = HUD.get("fone") or dados_fone()
    if not d["bluetooth"]:
        terminal("FONE", "erro", f"nenhum fone Bluetooth — o som está saindo por {d['saida']}")
        return "Nenhum fone conectado. O som está saindo pelo computador."
    terminal("FONE", "ok", f"{d['saida']} · bateria {d['bateria'] if d['bateria'] is not None else '?'}% · "
                           f"volume {d['volume']}%{' · MUDO' if d['mudo'] else ''} · {d['codec']} {d['perfil']}")
    if d["bateria"] is None:
        return "Fone conectado. Ele não informa a bateria."
    return f"Fone conectado, bateria em {d['bateria']} por cento."



# ------------------------------------------------- configurações do fone
# Página /fone (hud/fone.html), no cockpit (botão ⚙ do painel FONE) e no celular. Guardadas em .estado.json.
PREFS_PADRAO = {"eq": "normal", "voz": 100, "abaixar": 20, "pausar_ao_desconectar": True, "aviso_bateria": True,
                "faixas": [0] * 9, "spl_ref": 100, "ultimo_fone": "", "ultimo_nome": ""}
# Equalizador da MÚSICA da Torre: filtros do ffmpeg dentro do mpv (não mexe no som do resto do PC).
# t: graves = "bass" (prateleira baixa) · agudos = "treble" (prateleira alta) · pico = "equalizer" (sino)
#    passa-alta = "highpass" · compressor = "acompressor". f em Hz, g em dB, q = largura.
# As contas de cada um (as mesmas do ffmpeg, conferidas medindo) estão em hud/eq.js; a página /fone desenha a curva.
FAIXAS_HZ = [60, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
Q_FAIXA = 1.41  # 1 oitava de largura: Q = √2 / (2 − 1)
EQS = {"normal": ("NORMAL", [], "Sem filtro: o som sai como veio."),
       "graves": ("GRAVES+", [{"t": "graves", "f": 100, "g": 6}],
                  "Prateleira baixa: sobe tudo abaixo de ~100 Hz, até +6 dB (bumbo e baixo)."),
       "agudos": ("AGUDOS+", [{"t": "agudos", "f": 4000, "g": 5}],
                  "Prateleira alta: sobe tudo acima de ~4 kHz, até +5 dB (pratos, brilho, chiado do “s”)."),
       "rock": ("ROCK (V)", [{"t": "graves", "f": 100, "g": 4}, {"t": "agudos", "f": 5000, "g": 4},
                             {"t": "pico", "f": 900, "g": -2, "q": 1}],
                "Curva em V: +4 dB nos graves, +4 dB nos agudos e −2 dB em 900 Hz (tira o “som de caixa” dos médios)."),
       "voz": ("VOZ · PODCAST", [{"t": "passa-alta", "f": 120}, {"t": "pico", "f": 2500, "g": 4, "q": 1}],
               "Corta o que fica abaixo de 120 Hz (ronco) e sobe 4 dB em 2,5 kHz, onde fica a clareza da fala."),
       "noite": ("NOITE · SEM PICOS", [{"t": "compressor", "limiar": 0.125, "razao": 4, "ataque": 20, "soltura": 250,
                                        "ganho": 2}],
                 "Compressor: acima de −18 dBFS, cada 4 dB a mais viram 1 dB; depois +6 dB. Os picos encolhem, "
                 "o baixinho sobe: dá para ouvir baixo sem perder as falas."),
       "personalizado": ("PERSONALIZADO", None, "9 faixas de 1 oitava (60 Hz a 16 kHz) que você ajusta de −12 a +12 dB.")}
# Perfis Bluetooth com nomes de gente.
PERFIS = {"a2dp-sink": ("MÚSICA · SBC", "som de música, padrão"),
          "a2dp-sink-sbc_xq": ("MÚSICA · SBC-XQ", "melhor qualidade; gasta um pouco mais de bateria"),
          "a2dp-sink-aac": ("MÚSICA · AAC", "boa qualidade"),
          "a2dp-sink-aptx": ("MÚSICA · aptX", "boa qualidade"),
          "a2dp-sink-ldac": ("MÚSICA · LDAC", "a melhor qualidade"),
          "headset-head-unit": ("LIGAÇÃO · mSBC", "liga o microfone do fone; som de música fica pior"),
          "headset-head-unit-cvsd": ("LIGAÇÃO · CVSD", "microfone do fone, som de telefone antigo")}


def _carregar_prefs():
    try:
        salvas = json.loads(ESTADO.read_text()).get("fone_prefs", {}) if ESTADO.exists() else {}
    except ValueError:
        salvas = {}
    return {**PREFS_PADRAO, **salvas}


PREFS = _carregar_prefs()
PREFS["faixas"] = ([float(g) for g in PREFS["faixas"]] + [0.0] * 9)[:9]  # lista própria, sempre com 9 faixas


def salvar_prefs():
    estado = json.loads(ESTADO.read_text()) if ESTADO.exists() else {}
    estado["fone_prefs"] = PREFS
    ESTADO.write_text(json.dumps(estado, ensure_ascii=False))


def filtros_do_modo(nome=None):
    nome = nome or PREFS["eq"]
    if nome == "personalizado":
        return [{"t": "pico", "f": f, "g": g, "q": Q_FAIXA} for f, g in zip(FAIXAS_HZ, PREFS["faixas"])]
    return EQS.get(nome, EQS["normal"])[1]


def _ffmpeg(f, i):
    """Um filtro da lista → texto do ffmpeg. Os picos ganham nome (equalizer@b0…) para mudar ao vivo."""
    if f["t"] == "graves":
        return f"bass=f={f['f']}:g={f['g']}"
    if f["t"] == "agudos":
        return f"treble=f={f['f']}:g={f['g']}"
    if f["t"] == "pico":
        return f"equalizer@b{i}=f={f['f']}:t=q:w={f.get('q', 1)}:g={f['g']}"
    if f["t"] == "passa-alta":
        return f"highpass=f={f['f']}"
    return (f"acompressor=threshold={f['limiar']}:ratio={f['razao']}:attack={f['ataque']}:release={f['soltura']}"
            f":makeup={f['ganho']}")


def filtro_eq():
    """Filtro do mpv para o modo de som atual ("" = nenhum). O rótulo @eq permite mudar uma faixa sem cortar a música."""
    fs = filtros_do_modo()
    return f"@eq:lavfi=[{','.join(_ffmpeg(f, i) for i, f in enumerate(fs))}]" if fs else ""


def aplicar_eq():
    if mpv("get_property", "pid") is not None:
        mpv("set_property", "af", filtro_eq())


class Ouvido:
    """Escuta o que está saindo no fone (o "monitor" da saída de som padrão) para o medidor de dB e o espectro.
    Só liga enquanto a página de som pede (/som.json) e desliga sozinho 5 s depois. Nada é gravado em disco."""
    TAXA, JANELA = 48000, 4096

    def __init__(self):
        self.proc, self.visto, self.ultimo = None, 0, 0
        self.janela, self.picos = b"", []
        self.trava = threading.Lock()

    def ler(self):
        import base64
        self.visto = time.time()
        with self.trava:
            if not self.proc or self.proc.poll() is not None:
                self.proc = subprocess.Popen(["pw-record", "-a", "-P", "{ stream.capture.sink = true }",
                                              "--rate", str(self.TAXA), "--channels", "1", "--format", "s16", "-"],
                                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                threading.Thread(target=self._ler_sempre, args=(self.proc,), daemon=True).start()
            vivo = time.time() - self.ultimo < 1
            pico = max(self.picos) if self.picos and vivo else 0
            return {"taxa": self.TAXA, "vivo": vivo, "amostras": base64.b64encode(self.janela if vivo else b"").decode(),
                    "pico": round(20 * __import__("math").log10(pico / 32768), 1) if pico else -120}

    def _ler_sempre(self, proc):
        from array import array
        while True:
            bloco = proc.stdout.read(4800 * 2)  # 100 ms
            if not bloco or time.time() - self.visto > 5:
                break
            a = array("h", bloco[: len(bloco) // 2 * 2])
            with self.trava:
                self.janela = (self.janela + bloco)[-self.JANELA * 2:]
                self.picos = (self.picos + [max(max(a), -min(a)) if a else 0])[-10:]  # pico do último 1 s
                self.ultimo = time.time()
        proc.terminate()


OUVIDO = Ouvido()


def perfis_do_fone(dispositivo):
    """Perfis que o fone aceita (pw-dump do dispositivo Bluetooth): [{indice, nome, rotulo, dica, ativo}]."""
    try:
        params = json.loads(_rodar("pw-dump", str(dispositivo)) or "[]")[0]["info"]["params"]
    except (ValueError, IndexError, KeyError):
        return []
    atual = {p.get("index") for p in params.get("Profile", [])}
    return [{"indice": p["index"], "nome": p["name"], "rotulo": PERFIS.get(p["name"], (p["name"].upper(), ""))[0],
             "dica": PERFIS.get(p["name"], ("", p.get("description", "")))[1], "ativo": p["index"] in atual}
            for p in params.get("EnumProfile", []) if p.get("name") != "off" and p.get("available") != "no"]


def configurar_fone(acao):
    """'fone:...' vindo da página /fone. Escreve no terminal o que fez; devolve True se fez."""
    chave, _, valor = acao[5:].partition("=")
    d = HUD.get("fone") or dados_fone()
    numero = lambda mini, maxi: max(mini, min(maxi, int(float(valor))))
    if chave == "volume":
        n = numero(0, 100)
        _rodar("wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{n}%")
        terminal("FONE", "ok", f"comando efetuado — volume do fone em {n}%")
    elif chave == "mudo":
        _rodar("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle")
        terminal("FONE", "ok", "comando efetuado — " + ("som de volta" if d.get("mudo") else "fone no mudo"))
    elif chave == "eq" and valor in EQS:
        PREFS["eq"] = valor
        salvar_prefs()
        aplicar_eq()
        terminal("FONE", "ok", f"comando efetuado — som da música: {EQS[valor][0]}")
        return True
    elif chave == "faixa":  # faixa=<0-8>:<dB>[:q]   (q = enquanto arrasta: sem linha no terminal)
        partes = valor.split(":")
        i, g = int(partes[0]), max(-12.0, min(12.0, round(float(partes[1]) * 2) / 2))
        if not 0 <= i < len(FAIXAS_HZ):
            raise ValueError(valor)
        PREFS["faixas"][i] = g
        if PREFS["eq"] != "personalizado":
            PREFS["eq"] = "personalizado"
            aplicar_eq()
        elif not mpv_ok("af-command", "eq", "g", str(g), f"equalizer@b{i}"):  # muda ao vivo, sem cortar
            aplicar_eq()
        if len(partes) < 3:
            salvar_prefs()
            hz = FAIXAS_HZ[i]
            terminal("FONE", "ok", f"comando efetuado — faixa {hz // 1000 if hz >= 1000 else hz} "
                                   f"{'kHz' if hz >= 1000 else 'Hz'} em {g:+g} dB (personalizado)")
        return True
    elif chave == "zerar":
        PREFS["faixas"] = [0] * len(FAIXAS_HZ)
        salvar_prefs()
        if PREFS["eq"] == "personalizado":
            aplicar_eq()
        terminal("FONE", "ok", "comando efetuado — faixas do personalizado zeradas")
        return True
    elif chave == "spl":
        PREFS["spl_ref"] = numero(80, 125)
        salvar_prefs()
        terminal("FONE", "ok", f"comando efetuado — referência do fone: {PREFS['spl_ref']} dB SPL em 0 dBFS")
        return True
    elif chave == "perfil":
        escolhido = next((p for p in d.get("perfis", []) if str(p["indice"]) == valor), None)
        if not escolhido or not d.get("dispositivo"):
            terminal("FONE", "erro", "esse modo não existe neste fone")
            return False
        _rodar("wpctl", "set-profile", str(d["dispositivo"]), str(escolhido["indice"]))
        terminal("FONE", "ok", f"comando efetuado — modo do fone: {escolhido['rotulo']} ({escolhido['dica']})")
    elif chave in ("voz", "abaixar"):
        PREFS[chave] = numero(10, 100) if chave == "voz" else numero(0, 70)
        salvar_prefs()
        terminal("FONE", "ok", f"comando efetuado — " + (f"voz da Torre em {PREFS['voz']}%" if chave == "voz" else
                                                         f"a música baixa para {PREFS['abaixar']}% quando a Torre fala"))
        return True
    elif chave in ("pausar_ao_desconectar", "aviso_bateria"):
        PREFS[chave] = valor == "on"
        salvar_prefs()
        nome = {"pausar_ao_desconectar": "pausar a música se o fone desconectar", "aviso_bateria": "aviso de bateria baixa"}[chave]
        terminal("FONE", "ok", f"comando efetuado — {nome}: {'ligado' if PREFS[chave] else 'desligado'}")
        return True
    elif chave in ("conectar", "desconectar"):
        mac = d.get("endereco") or PREFS["ultimo_fone"]
        if not mac:
            terminal("FONE", "erro", "não sei qual fone conectar: pareie ele uma vez pelas configurações do PC")
            return False
        terminal("FONE", "info", f"{chave}… ({PREFS['ultimo_nome'] or mac})")
        saida = _rodar("bluetoothctl", "--timeout", "15", {"conectar": "connect", "desconectar": "disconnect"}[chave], mac)
        ok = "successful" in saida.lower() or "successfully" in saida.lower()
        terminal("FONE", "ok" if ok else "erro", f"{'conectado' if chave == 'conectar' else 'desconectado'}" if ok
                 else f"não deu para {chave} — o fone está ligado e perto?")
    else:
        terminal("FONE", "erro", f"opção desconhecida: {acao[5:]}")
        return False
    time.sleep(0.4)
    try:
        HUD["fone"] = dados_fone()  # a página vê a mudança na hora
    except Exception:
        pass
    return True


# -------------------------------------------------------------- conversa
# Bate-papo livre ("Torre, modo conversa"): grava a sua pergunta e manda o ÁUDIO para o Gemini (Google, chave grátis),
# que entende a fala, pede pesquisas na internet quando precisa e devolve uma resposta curta que a Torre fala.
# Só liga com a chave grátis do Gemini em config.json → conversa → chave_gemini. Fora desse modo, nada sai do PC.
ENVIAR = ("manda", "mande", "mandar", "envia", "envie", "enviar")
CHAVES_CONVERSA = {"conversa", "conversar", "papo", "pergunta", "perguntar", "pesquisa", "pesquisar"}
FIM_CONVERSA = {"chega", "tchau", "sair", "parar", "encerrar", "desligar"}
# O bate-papo escrito (página /papo, no PC e no celular) e a conversa por voz são UMA conversa só: dá para escrever,
# depois falar, e a Torre segue o assunto. Fica guardada em .papo.json (só neste PC); o botão LIMPAR apaga.
PAPO_ARQ = AQUI / ".papo.json"
TRAVA_PAPO = threading.Lock()
PEDIDOS = []  # pedidos do painel para o laço de ouvir ("conversa" = começar a conversa por voz quando estiver livre)
try:
    PAPO = json.loads(PAPO_ARQ.read_text(encoding="utf-8"))[-80:]
except (OSError, ValueError):
    PAPO = []


def anotar_papo(de, texto, via, fontes=(), erro=False):
    """Uma mensagem na conversa: de = "voce" ou "torre"; via = "texto" ou "voz"."""
    with TRAVA_PAPO:
        PAPO.append({"de": de, "texto": texto, "via": via, "hora": datetime.now().strftime("%d/%m %H:%M"),
                     "fontes": list(fontes)[:4], **({"erro": True} if erro else {})})
        del PAPO[:-80]
        try:
            PAPO_ARQ.write_text(json.dumps(PAPO, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass


def historico_papo(n=12, extra=None):
    """As últimas mensagens no formato do Gemini, para ele seguir o assunto. Avisos de erro ficam de fora;
    mensagens seguidas do mesmo lado viram uma só (o Gemini quer você/ele alternados, começando por você)."""
    with TRAVA_PAPO:
        ultimas = [m for m in PAPO if not m.get("erro")][-n:]
    conteudos = []
    for papel, partes in [("user" if m["de"] == "voce" else "model", [{"text": m["texto"]}]) for m in ultimas] + (
            [("user", extra)] if extra else []):
        if not conteudos and papel == "model":
            continue
        if conteudos and conteudos[-1]["role"] == papel:
            conteudos[-1]["parts"] = conteudos[-1]["parts"] + partes
        else:
            conteudos.append({"role": papel, "parts": list(partes)})
    return conteudos


def gravar(espera=8.0, silencio=1.3, maximo=25.0):
    """Grava a fala livre: começa quando a voz passa do ruído da sala, para depois de 1,3 s de silêncio.
    Devolve (wav em bytes, segundos) ou None se ninguém falou em 'espera' segundos."""
    import io
    import wave
    from array import array
    mic = abrir_mic()
    try:
        ruido, antes, fala = [], [], []
        acima = quieto = 0
        inicio = time.time()
        while True:
            bloco = mic.stdout.read(BLOCO)
            if not bloco:
                return None
            a = array("h", bloco[: len(bloco) // 2 * 2])
            rms = (sum(x * x for x in a[::4]) / max(1, len(a) // 4)) ** 0.5
            HUD["nivel"] = min(100, int(rms / 60))
            if len(ruido) < 5:  # 0,5 s para medir o ruído da sala
                ruido.append(rms)
                antes.append(bloco)
                continue
            limiar = max(350.0, 3 * sorted(ruido)[1])
            if not fala:
                antes = (antes + [bloco])[-4:]  # guarda um pedacinho de antes, para não cortar a 1ª sílaba
                acima = acima + 1 if rms > limiar else 0
                if acima >= 2:
                    fala = list(antes)
                elif time.time() - inicio > espera:
                    return None
            else:
                fala.append(bloco)
                quieto = quieto + 1 if rms < limiar else 0
                if quieto * 0.1 >= silencio or len(fala) * 0.1 >= maximo:
                    break
    finally:
        mic.kill()
        HUD["nivel"] = 0
    saida = io.BytesIO()
    with wave.open(saida, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"".join(fala))
    return saida.getvalue(), len(fala) * 0.1


def quem_e_a_torre():
    agora = datetime.now()
    return (f"Você é a Torre, a assistente de voz do usuário, que mora em {CONF['cidade']['nome']} (SP, Brasil). "
            f"Agora é {DIAS[agora.weekday()]}, {agora.day} de {MESES[agora.month - 1]} de {agora.year}, "
            f"{agora.hour}h{agora.minute:02d}. ")


def dados_da_torre():
    return (f" Dados da própria Torre agora (use se perguntarem): clima — {clima()} Remada — {remada()}"
            if HUD.get("clima") and HUD.get("remada") else "")


def instrucao_conversa():
    return (quem_e_a_torre() + "O usuário fala com você por áudio e a sua resposta vai ser lida em voz "
            "alta: responda em português do Brasil, em tom de conversa, curto (no máximo 3 ou 4 frases), sem "
            "markdown, sem listas, sem emojis e sem links. Use a ferramenta pesquisar sempre que a pergunta depender "
            "de algo atual ou que você não sabe com certeza (notícias, preços, placares, lançamentos, pessoas). "
            "Formato OBRIGATÓRIO, em duas linhas: 'PERGUNTA: ' + a transcrição fiel do que o usuário disse; "
            "'RESPOSTA: ' + a sua resposta. Se o áudio estiver vazio ou não der para entender, deixe a PERGUNTA "
            "vazia e responda 'RESPOSTA: Não entendi, pode repetir?'. Se o usuário quiser encerrar a conversa "
            "(tchau, chega, pode parar, é só isso), responda exatamente 'RESPOSTA: FIM'." + dados_da_torre())


def instrucao_papo():
    return (quem_e_a_torre() + "Agora o usuário ESCREVE para você no bate-papo do painel da Torre (as mensagens "
            "anteriores podem ter sido faladas: é a mesma conversa). Responda em português do Brasil, em texto "
            "simples e sem markdown (nada de asteriscos, #, tabelas ou links), em no máximo dois parágrafos curtos; "
            "listas simples com hífen podem. Use a ferramenta pesquisar sempre que a pergunta depender de algo atual "
            "ou que você não sabe com certeza (notícias, preços, placares, lançamentos, pessoas)." + dados_da_torre())


# Os "lite" respondem em ~1-3 s; os flash grandes pensam 17-28 s (e vivem lotados no plano grátis) — ruim para voz.
MODELOS_RESERVA = ["gemini-flash-lite-latest", "gemini-3.5-flash-lite", "gemini-flash-latest"]
# A pesquisa embutida do Google não existe no plano grátis do Gemini: a Torre pesquisa sozinha (grátis, sem cadastro)
# na Wikipédia e no Google Notícias, quando o Gemini pede pela ferramenta "pesquisar".
FERRAMENTAS = [{"functionDeclarations": [{
    "name": "pesquisar",
    "description": ("Pesquisa na internet (Wikipédia em português + Google Notícias do Brasil). Use para fatos que "
                    "você não sabe com certeza e para tudo que é recente: notícias, resultados de jogos, preços, "
                    "cotações, lançamentos, eventos, pessoas."),
    "parameters": {"type": "OBJECT", "properties": {
        "consulta": {"type": "STRING", "description": "o que pesquisar, em poucas palavras"}}, "required": ["consulta"]},
}]}]
AGENTE = {"User-Agent": "TorreAssistenteDeVoz/1.0 (uso pessoal)"}


def pesquisar_web(consulta):
    """Até 3 verbetes da Wikipédia (com resumo do 1º) + até 5 manchetes recentes do Google Notícias."""
    import urllib.parse
    import xml.etree.ElementTree as ET
    q = urllib.parse.quote(consulta)
    achados = []
    try:
        pedido = urllib.request.Request("https://pt.wikipedia.org/w/api.php?action=query&list=search&format=json"
                                        f"&utf8=1&srlimit=3&srsearch={q}", headers=AGENTE)
        with urllib.request.urlopen(pedido, timeout=10) as r:
            verbetes = json.load(r)["query"]["search"]
        for i, v in enumerate(verbetes):
            trecho = re.sub(r"<.*?>", "", v.get("snippet", ""))
            if i == 0:
                titulo = urllib.parse.quote(v["title"].replace(" ", "_"))
                pedido = urllib.request.Request(f"https://pt.wikipedia.org/api/rest_v1/page/summary/{titulo}", headers=AGENTE)
                try:
                    with urllib.request.urlopen(pedido, timeout=10) as r:
                        trecho = json.load(r).get("extract") or trecho
                except Exception:
                    pass
            achados.append({"fonte": f"Wikipédia: {v['title']}", "texto": trecho[:900]})
    except Exception as erro:
        print(f"   (pesquisa Wikipédia: {erro})", flush=True)
    try:
        pedido = urllib.request.Request(f"https://news.google.com/rss/search?q={q}&hl=pt-BR&gl=BR&ceid=BR:pt-419",
                                        headers=AGENTE)
        with urllib.request.urlopen(pedido, timeout=10) as r:
            canal = ET.fromstring(r.read())
        for item in canal.iter("item"):
            fonte = item.findtext("source") or "Google Notícias"
            achados.append({"fonte": fonte, "texto": item.findtext("title", ""), "data": item.findtext("pubDate", "")})
            if len(achados) >= 8:
                break
    except Exception as erro:
        print(f"   (pesquisa notícias: {erro})", flush=True)
    return achados


def chamar_gemini(conteudos, instrucao=None, ferramentas=True, config=None, modelo=None):
    c = CONF.get("conversa", {})
    corpo = {"system_instruction": {"parts": [{"text": instrucao or instrucao_conversa()}]}, "contents": conteudos}
    if ferramentas:
        corpo["tools"] = FERRAMENTAS
    if config:
        corpo["generationConfig"] = config
    corpo = json.dumps(corpo).encode()
    modelos = list(dict.fromkeys([m for m in (modelo, c.get("modelo")) if m] + MODELOS_RESERVA))
    for i, modelo in enumerate(modelos):
        pedido = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent", data=corpo,
            headers={"Content-Type": "application/json", "x-goog-api-key": c.get("chave_gemini", "").strip()})
        ultimo = i == len(modelos) - 1
        try:
            with urllib.request.urlopen(pedido, timeout=45 if ultimo else 20) as r:
                return json.load(r)
        except urllib.error.HTTPError as erro:
            # 404 = nome que não existe mais; 429 = limite grátis desse modelo; 500/503 = Google lotado → tenta o próximo
            if erro.code in (404, 429, 500, 503) and not ultimo:
                print(f"   (Gemini {modelo}: erro {erro.code}, tentando {modelos[i + 1]})", flush=True)
                continue
            raise
        except (TimeoutError, urllib.error.URLError):  # demorou demais (ou falhou a conexão) → tenta o próximo
            if not ultimo:
                print(f"   (Gemini {modelo}: sem resposta, tentando {modelos[i + 1]})", flush=True)
                continue
            raise


def rodada_gemini(conteudos, instrucao=None, mostrar=True):
    """Chama o Gemini; se ele pedir, pesquisa na internet e devolve os achados (no máximo 2 rodadas de pesquisa).
    Devolve (texto da resposta, fontes). mostrar=False: não mexe no estado do cockpit (bate-papo escrito)."""
    fontes, texto = [], ""
    for _ in range(3):
        cand = (chamar_gemini(conteudos, instrucao=instrucao).get("candidates") or [{}])[0]
        conteudo = cand.get("content") or {"role": "model", "parts": []}
        chamadas = [p["functionCall"] for p in conteudo.get("parts", []) if "functionCall" in p]
        texto = "".join(p.get("text", "") for p in conteudo.get("parts", []) if not p.get("thought"))
        if not chamadas:
            break
        conteudos.append(conteudo)  # devolve exatamente o que veio (o Gemini 3 confere a "assinatura" do raciocínio)
        respostas = []
        for chamada in chamadas:
            consulta = (chamada.get("args") or {}).get("consulta", "")
            if mostrar:
                hud(estado="pesquisando")
            terminal("PESQUISA", "info", f"pesquisando na internet: “{consulta}”")
            achados = pesquisar_web(consulta)
            fontes += [a["fonte"] for a in achados if a["fonte"] not in fontes]
            resposta = {"name": chamada.get("name", "pesquisar"), "response": {"resultados": achados}}
            if "id" in chamada:
                resposta["id"] = chamada["id"]
            respostas.append({"functionResponse": resposta})
        conteudos.append({"role": "user", "parts": respostas})
    return texto, fontes


def perguntar_gemini(audio):
    """Manda o áudio (e a conversa até aqui) para o Gemini. Devolve (pergunta transcrita, resposta, fontes)."""
    import base64
    conteudos = historico_papo(extra=[
        {"inline_data": {"mime_type": "audio/wav", "data": base64.b64encode(audio).decode()}},
        {"text": "(pergunta em áudio; responda no formato combinado)"}])
    texto, fontes = rodada_gemini(conteudos)
    m_perg = re.search(r"PERGUNTA:\s*(.*)", texto)
    m_resp = re.search(r"RESPOSTA:\s*(.*)", texto, re.S)
    pergunta = m_perg.group(1).strip() if m_perg else ""
    resposta = (m_resp.group(1) if m_resp else texto).strip()
    resposta = re.sub(r"\s*\[\d+(,\s*\d+)*\]|[*#_`]", "", resposta).strip()  # tira marcas que a voz leria
    if pergunta and resposta.upper().rstrip(".") != "FIM":
        anotar_papo("voce", pergunta, "voz")
        anotar_papo("torre", resposta, "voz", fontes)
    return pergunta, resposta, fontes


def conversar_texto(texto):
    """Bate-papo escrito (página /papo): manda a mensagem, com a conversa até aqui, e anota a resposta."""
    c = CONF.get("conversa", {})
    anotar_papo("voce", texto, "texto")
    aviso = ("o bate-papo está desligado: config.json → conversa → ligado: true" if not c.get("ligado", True) else
             "falta a chave grátis do Gemini: config.json → conversa → chave_gemini (veja o LEIA-ME)"
             if not c.get("chave_gemini", "").strip() else "")
    if not aviso:
        terminal("BATE-PAPO", "info", f"“{texto[:60]}” — pensando…")
        try:
            resposta, fontes = rodada_gemini(historico_papo(), instrucao_papo(), mostrar=False)
        except Exception as erro:
            aviso = erro_gemini(erro)[0]
    if aviso:
        anotar_papo("torre", aviso, "texto", erro=True)
        terminal("BATE-PAPO", "erro", aviso)
        return False
    resposta = re.sub(r"\s*\[\d+(,\s*\d+)*\]|\*\*|__|`|^#+\s*", "", resposta, flags=re.M).strip()
    anotar_papo("torre", resposta or "Não consegui responder agora. Tenta de novo?", "texto", fontes)
    terminal("BATE-PAPO", "ok", "respondi no painel" + (f" · fontes: {', '.join(fontes[:3])}" if fontes else ""))
    return True


def comando_papo(acao):
    """Botões da página BATE-PAPO: ver, diz:<texto>, falar:<n> (a Torre lê em voz alta), email:<n>, voz, limpar."""
    tipo, _, resto = acao.partition(":")
    feito = True
    if tipo == "diz":
        texto = " ".join(resto.split())[:1500]
        feito = bool(texto) and conversar_texto(texto)
    elif tipo == "falar":
        try:
            AVISOS.append(PAPO[int(resto)]["texto"])
            terminal("BATE-PAPO", "info", "vou ler essa resposta em voz alta assim que estiver livre")
        except (ValueError, IndexError):
            feito = False
    elif tipo == "email":
        try:
            feito = mandar_resposta(int(resto))
        except ValueError:
            feito = False
    elif tipo == "voz":
        if "conversa" not in PEDIDOS:
            PEDIDOS.append("conversa")
        terminal("BATE-PAPO", "info", "conversa por voz pedida pelo painel — fale depois de “pode perguntar”")
    elif tipo == "limpar":
        with TRAVA_PAPO:
            PAPO.clear()
            PAPO_ARQ.unlink(missing_ok=True)
        terminal("BATE-PAPO", "ok", "conversa apagada")
    with TRAVA_PAPO:
        papo = list(PAPO)
    return {"ok": feito, "papo": papo, "estado": HUD["estado"], "pedido_voz": "conversa" in PEDIDOS,
            "linha": next((l for l in reversed(HUD["term"]) if l["cmd"] == ("E-MAIL" if tipo == "email" else "BATE-PAPO")), None)}


def erro_gemini(erro):
    """Explica (curto) por que o Gemini não respondeu: (texto do terminal, frase falada)."""
    if isinstance(erro, urllib.error.HTTPError):
        try:
            detalhe = json.loads(erro.read()).get("error", {}).get("message", "")
        except Exception:
            detalhe = ""
        if erro.code == 429:
            return "limite grátis do Gemini acabou por agora — tente mais tarde", "Acabou o limite grátis por agora. Tenta mais tarde."
        if erro.code in (400, 401, 403) and ("key" in detalhe.lower() or erro.code != 400):
            return f"o Gemini recusou a chave ({erro.code}): confira conversa → chave_gemini no config.json", "O Gemini recusou a chave. Confere a chave no config."
        if erro.code == 404:
            return "modelo do Gemini não encontrado: troque conversa → modelo no config.json", "Não achei o modelo do Gemini."
        return f"Gemini respondeu erro {erro.code}: {detalhe[:120]}", "O Gemini deu erro. Tenta de novo daqui a pouco."
    return f"sem conexão com o Gemini ({erro.__class__.__name__})", "Não consegui falar com a internet agora."


def modo_conversa():
    c = CONF.get("conversa", {})
    if not c.get("ligado", True):
        terminal("CONVERSA", "erro", "modo conversa desligado (config.json → conversa → ligado: true)")
        falar("O modo conversa está desligado no config.")
        return
    if not c.get("chave_gemini", "").strip():
        terminal("CONVERSA", "erro", "falta a chave grátis do Gemini: config.json → conversa → chave_gemini (veja o LEIA-ME)")
        falar("Para conversar eu preciso da chave grátis do Gemini. Está explicado no leia-me.")
        return
    terminal("CONVERSA", "ok", "modo conversa ligado — pergunte o que quiser · “chega” ou 8 s calado encerra")
    falar("Modo conversa. Pode perguntar.", manter_baixo=True)
    while True:
        hud(estado="conversa", parcial="")
        abaixar_volume()  # música baixinha a conversa toda
        gravado = gravar()
        if gravado is None:
            terminal("CONVERSA", "info", "silêncio — modo conversa encerrado")
            falar("Saindo do modo conversa.")
            break
        audio, segundos = gravado
        hud(estado="pesquisando")
        terminal("CONVERSA", "info", f"pensando… ({num(segundos)} s de áudio para o Gemini; ele pesquisa na internet se precisar)")
        try:
            pergunta, resposta, fontes = perguntar_gemini(audio)
        except Exception as erro:
            texto, fala = erro_gemini(erro)
            terminal("CONVERSA", "erro", texto)
            falar(fala)
            break
        if pergunta:
            terminal("", "ouviu", f"“{pergunta}”")
            hud(ouviu=pergunta)
        if resposta.upper().rstrip(".") == "FIM" or set(sem_acento(pergunta).split()) & FIM_CONVERSA:
            terminal("CONVERSA", "ok", "encerrada — de volta aos comandos")
            falar("Beleza. Saindo do modo conversa.")
            break
        terminal("CONVERSA", "ok", resposta + (f"  · fontes: {', '.join(fontes[:3])}" if fontes else ""))
        falar(resposta or "Não entendi, pode repetir?", manter_baixo=True)
    restaurar_volume()
    hud(estado="escutando")


# --------------------------------------------------------------- ouvir
def sem_acento(t):
    return "".join(c for c in unicodedata.normalize("NFD", t.lower()) if unicodedata.category(c) != "Mn")


def consulta(cmd, func, resumo):
    """Clima, remada, e-mails...: escreve no terminal o que achou e devolve a frase falada."""
    try:
        frase = func()
    except Exception as erro:  # sem internet, servidor fora etc.
        print(f"   (erro em {func.__name__}: {erro})", flush=True)
        terminal(cmd, "erro", f"não consegui consultar agora ({erro.__class__.__name__})")
        return f"Não consegui ver {'o clima' if cmd == 'CLIMA' else 'as condições de remada'} agora."
    terminal(cmd, "ok", resumo())
    return frase


def cmd_clima(p):
    return consulta("CLIMA", clima, lambda: "{agora}° agora · {ceu} · mín {min}° máx {max}° · chuva {chuva}%".format(**HUD["clima"]))


def cmd_remada(p):
    return consulta("REMADA", remada, lambda: ("{nota_} · vento {vento}kn rajada {rajada}kn · onda {onda}m · "
                                              "calmaria às {melhor_hora}h").format(**HUD["remada"], nota_={"boa": "BOA", "media": "MÉDIA", "ruim": "RUIM"}[HUD["remada"]["nota"]]))


def cmd_emails(p):
    terminal("E-MAILS", "info", "consultando a caixa de entrada…")
    frase = seguro(emails)
    terminal("E-MAILS", "erro" if frase.startswith(("O e-mail ainda", "Não consegui")) else "ok", frase)
    return frase


def cmd_mandar_email(p):
    """“Torre, manda por e-mail”: manda a última resposta da conversa (voz ou bate-papo)."""
    with TRAVA_PAPO:
        i = next((j for j in range(len(PAPO) - 1, -1, -1) if PAPO[j]["de"] == "torre" and not PAPO[j].get("erro")), None)
    if i is None:
        terminal("E-MAIL", "erro", "ainda não tem resposta minha na conversa para mandar")
        return "Ainda não tenho nenhuma resposta para mandar."
    return "Mandei para o seu e-mail." if mandar_resposta(i) else "Não consegui mandar o e-mail. O motivo está no painel."


def cmd_hora(p):
    terminal("HORA", "ok", datetime.now().strftime("%H:%M"))
    return hora()


def cmd_data(p):
    terminal("DATA", "ok", data_hoje().removeprefix("Hoje é ").rstrip("."))
    return data_hoje()


def cmd_resumo(p):
    terminal("RESUMO", "info", "montando o bom dia: data, clima, remada e e-mails…")
    frase = bom_dia()
    terminal("RESUMO", "ok", "resumo do dia falado")
    return frase


def abrir_vscode():
    """Abre o VS Code (instalado em ~/tools/vscode, comando `code`) na pasta Mello. Sai da Torre: não fecha junto."""
    code = shutil.which("code") or str(Path.home() / "tools" / "vscode" / "bin" / "code")
    if not Path(code).exists():
        raise FileNotFoundError("VS Code não encontrado em ~/tools/vscode")
    subprocess.Popen([code, str(AQUI.parent)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def cmd_vscode(p):
    try:
        abrir_vscode()
    except OSError as erro:
        terminal("VS CODE", "erro", f"não consegui abrir: {erro}")
        return "Não achei o VS Code."
    terminal("VS CODE", "ok", f"abrindo o VS Code na pasta {AQUI.parent.name}")
    return "Abrindo o VS Code."


def cmd_volume(delta):
    novo = mudar_volume(delta)
    return f"Volume {novo}." if novo is not None else "Não tem nada tocando."


def cmd_ajuda(p):
    terminal("AJUDA", "ok", "comandos: " + LISTA_DE_COMANDOS)
    return ("Música: modo rock, próxima, volta, pausa, continua e boa. "
            "Volume: aumenta e abaixa. E também clima, remada, e-mails, hora, resumo, fone para a bateria, código para "
            "abrir o VS Code, e modo conversa. Manda por e-mail me faz mandar a última resposta. Para me fechar, diga fechar; para recomeçar, reiniciar.")


LISTA_DE_COMANDOS = ("próxima · volta · pausa · continua · boa (salva a música) · modo rock · modo boas · "
                     "aumenta · abaixa (volume) · código (abre o VS Code) · clima · remada · e-mails · hora · resumo · fone (bateria) · modo conversa · "
                     "manda por e-mail (a última resposta) · ajuda · reiniciar · fechar")

COMANDOS = [  # (palavras que disparam, função); a 1ª que bater vence
    (("pausa", "pausar"), lambda p: controle("pausa")),
    (("continua", "continuar", "play"), lambda p: controle("continua")),
    (("proxima", "pula", "pular", "avanca"), lambda p: controle("proxima")),
    (("anterior", "volta", "voltar"), lambda p: controle("volta")),
    (("boa", "salva", "salvar", "gostei", "curti"), salvar_boa),  # antes de "música": "Torre, essa música é boa"
    (("aumenta", "aumentar", "sobe", "subir", "alto"), lambda p: cmd_volume(10)),  # antes de "música": "abaixa a música"
    (("abaixa", "abaixar", "desce", "descer", "baixo"), lambda p: cmd_volume(-10)),
    (("codigo", "editor", "visual", "estudio", "programar", "programacao"), cmd_vscode),
    (("modo", "musica", "toca", "tocar", "rock"), modo_musica),
    (("resumo",), cmd_resumo),
    (("remada", "remar", "remo", "mar", "onda", "ondas", "vento"), cmd_remada),
    (("clima", "tempo", "chuva", "temperatura", "previsao"), cmd_clima),
    (("email", "emails", "mensagens", "correio", "caixa"), cmd_emails),
    (("hora", "horas", "sao"), cmd_hora),
    (("dia", "data"), cmd_data),
    (("fone", "fones", "bateria", "carga", "ouvido"), cmd_fone),
    (("ajuda", "comandos"), cmd_ajuda),
]
# Comandos de uma palavra só: a Torre age assim que a palavra aparece (sem esperar você ficar em silêncio).
INSTANTANEOS = {p for chaves, _ in COMANDOS[:5] for p in chaves}
SAIR = ("tchau", "desligar", "desliga", "parar", "dormir", "fechar", "fecha", "feche", "encerrar", "encerra", "sair")
REINICIAR = ("reiniciar", "reinicia", "reinicie", "reiniciando")


def responder(frase):
    """Executa o pedido e fala a confirmação. Devolve 'ok', 'sair', 'reiniciar' ou 'repetir' (não entendeu)."""
    palavras = set(sem_acento(frase).split()) - {"[unk]"}
    if palavras & set(REINICIAR):
        terminal("REINICIAR", "ok", "reiniciando a Torre — volta em uns 5 s; a música continua e o cockpit reconecta sozinho")
        falar("Reiniciando. Já volto.")
        return "reiniciar"
    if palavras & set(SAIR):
        terminal("FECHAR", "ok", "fechando a Torre: escuta, cockpit e música — até mais")
        falar("Fechando a Torre. Até mais!")
        return "sair"
    enviar = palavras & set(ENVIAR) and palavras & {"email", "emails", "correio"}  # "Torre, manda por e-mail"
    if palavras & CHAVES_CONVERSA and not enviar:  # "Torre, modo conversa" (antes de "modo" da música)
        return "conversa"
    if enviar:  # antes de "e-mails" (que lê a caixa de entrada)
        func = cmd_mandar_email
    elif "bom" in palavras and "dia" in palavras:  # "Torre, bom dia" = resumo
        func = cmd_resumo
    elif palavras == {"bom"}:  # o reconhecedor às vezes troca "boa" por "bom"
        func = salvar_boa if tocando() else cmd_resumo
    else:
        func = next((f for chaves, f in COMANDOS if palavras & set(chaves)), None)
    if func:
        with TRAVA_CMD:
            resposta = func(palavras)
        if resposta:
            falar(resposta)
        return "ok"
    terminal("?", "erro", f"não entendi “{frase}” — repita, ou diga “Torre, ajuda” pra ver os comandos")
    falar("Não entendi. Pode repetir?", manter_baixo=True)
    return "repetir"


PREENCHIMENTO = ("que como esta está o a os as e de do da dos das pra para são tenho tem novos novas "
                 "qual quais hoje agora me fala diz diga ver olha olhe hein essa esse").split()


def vosk():
    L = ctypes.CDLL(str(MOD / "libvosk.so"))
    L.vosk_set_log_level(-1)
    L.vosk_model_new.restype = ctypes.c_void_p
    L.vosk_model_find_word.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    L.vosk_recognizer_new_grm.restype = ctypes.c_void_p
    L.vosk_recognizer_new_grm.argtypes = [ctypes.c_void_p, ctypes.c_float, ctypes.c_char_p]
    L.vosk_recognizer_accept_waveform.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    L.vosk_recognizer_result.restype = ctypes.c_char_p
    L.vosk_recognizer_result.argtypes = [ctypes.c_void_p]
    L.vosk_recognizer_partial_result.restype = ctypes.c_char_p
    L.vosk_recognizer_partial_result.argtypes = [ctypes.c_void_p]
    L.vosk_recognizer_reset.argtypes = [ctypes.c_void_p]
    modelo = L.vosk_model_new(str(MOD / "vosk-pt").encode())
    # Só as palavras que o Torre entende (+ [unk] para o resto): erra bem menos que o ditado livre.
    palavras = {sem_acento(CONF["nome"]), *SAIR, *PREENCHIMENTO, "previsão", "está", "são", "próxima", "música",
                "avança", "ligue", "liga", "coloca", "bota", "bom", "bate", "código", "estúdio", "programação", "por", *ENVIAR, *CHAVES_CONVERSA, *REINICIAR, *map(sem_acento, CONF.get("musica", {}))}
    for chaves, _ in COMANDOS:
        palavras.update(chaves)
    palavras = sorted(w for w in palavras if L.vosk_model_find_word(modelo, w.encode()) >= 0) + ["[unk]"]
    return L, L.vosk_recognizer_new_grm(modelo, 16000.0, json.dumps(palavras, ensure_ascii=False).encode())


def pedido_do(texto, nome, acordado):
    """O que vem depois do nome ('torre próxima' -> 'proxima'); None se a frase não era para a Torre."""
    palavras = [p for p in sem_acento(texto).split() if p != "[unk]"]
    if nome in palavras:
        return " ".join(palavras[palavras.index(nome) + 1:])
    return " ".join(palavras) if acordado and palavras else None


# ------------------------------------------------------------ registro (torre.log)
# A Torre roda num terminal que some junto com ela: sem isto, o motivo de um fechamento se perde.
# torre.log guarda quando ela ligou, cada saída com o motivo, erros (com o rastro do Python), quedas do microfone,
# quando o PC dormiu e um sinal de vida a cada 5 min. Se ela for morta sem chance de avisar (kill -9, falta de
# luz), a próxima vez que ligar anota que a sessão anterior sumiu e a hora do último sinal de vida.
REGISTRO = AQUI / "torre.log"
MIC_ERROS = AQUI / ".mic-erros.log"  # o que o arecord reclamou da última vez que foi aberto
SAIDA = {"motivo": "", "arquivo": None}
MIC = {"seguidas": 0, "caiu": False}


def registrar(msg):
    try:
        with open(REGISTRO, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%d/%m %H:%M:%S} [{os.getpid()}] {msg}\n")
    except OSError:
        pass


def _recuado(texto):
    return "".join("      " + linha for linha in texto.splitlines(True)).rstrip("\n")


def iniciar_registro(reinicio=False):
    """Liga o registro do modo ouvir: confere a sessão anterior, anota a partida e arma os ganchos de saída."""
    import faulthandler
    import signal
    import traceback
    if REGISTRO.exists() and REGISTRO.stat().st_size > 512 * 1024:  # ~1 mês; o anterior fica em torre.log.1
        REGISTRO.replace(AQUI / "torre.log.1")
    if REGISTRO.exists():  # a última sessão chegou a registrar a saída?
        aberta, ultima = None, ""
        for linha in REGISTRO.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]:
            if linha[:2].isdigit():
                ultima = linha
                if " ▶ " in linha:
                    aberta = linha
                elif " ■ " in linha or " ↻ " in linha:
                    aberta = None
        if aberta:
            registrar("⚠ a sessão anterior sumiu sem registrar a saída (morta de fora, travou ou o PC desligou); "
                      f"último sinal de vida: {ultima[:14]}")
    registrar(f"▶ ligou{' (reinício)' if reinicio else ''} · python {sys.version.split()[0]} · "
              f"jarvis.py de {datetime.fromtimestamp((AQUI / 'jarvis.py').stat().st_mtime):%d/%m %H:%M}")

    SAIDA["arquivo"] = open(REGISTRO, "a", encoding="utf-8")
    faulthandler.enable(file=SAIDA["arquivo"])  # se o Vosk (código em C) derrubar o Python, o rastro vem para cá

    def erro_fatal(tipo, valor, rastro):
        if issubclass(tipo, KeyboardInterrupt):
            SAIDA["motivo"] = "Ctrl+C no terminal"
        else:
            SAIDA["motivo"] = f"erro {tipo.__name__}: {valor}"
            registrar("✖ erro que fechou a Torre:\n" + _recuado("".join(traceback.format_exception(tipo, valor, rastro))))
        sys.__excepthook__(tipo, valor, rastro)

    def erro_de_fundo(a):
        nome = a.thread.name if a.thread else "?"
        registrar(f"⚠ erro numa tarefa de fundo ({nome}); a Torre seguiu:\n"
                  + _recuado("".join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback))))
        threading.__excepthook__(a)

    def sinal(num, _quadro):
        nome = signal.Signals(num).name
        SAIDA["motivo"] = {"SIGHUP": "a janela do terminal foi fechada (SIGHUP)",
                           "SIGTERM": "pedido de fechar vindo de fora (SIGTERM)"}.get(nome, nome)
        raise SystemExit(128 + num)  # sai pelo caminho normal: devolve o volume e fecha o microfone

    sys.excepthook, threading.excepthook = erro_fatal, erro_de_fundo
    for num in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(num, sinal)
    atexit.register(lambda: registrar(f"■ saiu: {SAIDA['motivo'] or 'fim normal'}"))
    threading.Thread(target=vigiar_registro, daemon=True, name="registro").start()


def vigiar_registro():
    """Sinal de vida a cada 5 min (com a memória livre) e aviso quando o PC dormiu: o relógio comum anda
    durante a suspensão e o monotônico não, então a diferença entre os dois é o tempo dormindo."""
    def ram():
        try:
            livre = int(re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text()).group(1)) // 1024
            minha = int(re.search(r"VmRSS:\s+(\d+)", Path("/proc/self/status").read_text()).group(1)) // 1024
            return f"RAM livre {livre} MB · Torre usa {minha} MB"
        except (OSError, AttributeError):
            return "RAM ?"
    parede, mono, vida = time.time(), time.monotonic(), time.monotonic()
    while True:
        time.sleep(30)
        agora_p, agora_m = time.time(), time.monotonic()
        dormiu = (agora_p - parede) - (agora_m - mono)
        if dormiu > 60:
            registrar(f"☾ o PC dormiu às {datetime.fromtimestamp(agora_p - dormiu):%H:%M} "
                      f"e acordou agora ({dormiu / 60:.0f} min)")
        parede, mono = agora_p, agora_m
        if agora_m - vida >= 300:
            registrar(f"· viva · {ram()}")
            vida = agora_m


def religar_mic(mic):
    """O arecord parou sozinho (ex.: o PC dormiu, acordou e o microfone sumiu por um instante). Antes a Torre
    fechava aqui, calada; agora anota o motivo e reabre. Se cair 5 vezes seguidas logo depois de abrir, desiste."""
    try:
        codigo = mic.wait(timeout=2)
    except subprocess.TimeoutExpired:
        mic.kill()
        codigo = "?"
    try:
        queixa = MIC_ERROS.read_text(errors="replace").strip().splitlines()[-1][:200]
    except (OSError, IndexError):
        queixa = ""
    durou = time.monotonic() - getattr(mic, "aberto_em", time.monotonic())
    MIC["seguidas"] = MIC["seguidas"] + 1 if durou < 10 else 1
    detalhe = f"arecord saiu com código {codigo}" + (f": {queixa}" if queixa else "")
    if MIC["seguidas"] > 5:
        SAIDA["motivo"] = f"o microfone não voltou depois de 5 tentativas ({detalhe})"
        terminal("TORRE", "erro", "o microfone não volta — fechando (o motivo fica em torre.log)")
        raise SystemExit(1)
    registrar(f"⚠ o microfone parou depois de {durou:.0f} s ({detalhe}); reabrindo")
    terminal("TORRE", "erro", "o microfone parou — reabrindo")
    MIC["caiu"] = True
    time.sleep(MIC["seguidas"])
    return abrir_mic()


BLOCO = 3200  # 0,1 s de áudio (16 kHz, 16 bits): quanto menor, mais rápido a Torre percebe o fim da fala
LEITURAS_ESTAVEIS = 3  # um comando instantâneo precisa aparecer igual em 3 leituras seguidas (~0,2 s)


def abrir_mic():
    with open(MIC_ERROS, "wb") as queixas:  # o que o arecord reclamar fica guardado (antes sumia com o terminal)
        mic = subprocess.Popen(["arecord", "-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "raw"],
                               stdout=subprocess.PIPE, stderr=queixas)
    mic.aberto_em = time.monotonic()
    return mic


def ouvir():
    from array import array
    if "--sem-hud" not in sys.argv:
        ligar_hud(abrir="--nao-abrir" not in sys.argv)
    L, rec = vosk()
    nome = sem_acento(CONF["nome"])
    threading.Thread(target=vigiar_fone, daemon=True).start()
    terminal("TORRE", "ok", f"no ar — diga “{CONF['nome']}” + pedido · {LISTA_DE_COMANDOS}")
    falar(f"{CONF['nome']} na escuta. É só chamar.")
    mic = abrir_mic()
    acordado_ate = 0.0
    candidato, vezes = None, 0
    try:
        while True:
            bloco = mic.stdout.read(BLOCO)
            if not bloco:  # o arecord parou sozinho: antes a Torre fechava aqui, sem dizer nada
                mic = religar_mic(mic)
                L.vosk_recognizer_reset(rec)
                continue
            if MIC["caiu"]:
                MIC["caiu"] = False
                registrar("✔ o microfone voltou")
                terminal("TORRE", "ok", "o microfone voltou")
            amostras = array("h", bloco[: len(bloco) // 2 * 2])
            HUD["nivel"] = min(100, int((sum(x * x for x in amostras[::8]) / max(1, len(amostras) // 8)) ** 0.5 / 60))
            agora = time.time()
            acordado = agora < acordado_ate
            if acordado_ate and not acordado:  # chamou "Torre" e não pediu nada a tempo
                acordado_ate = 0.0
                terminal("TORRE", "info", "nenhum pedido — voltei a esperar o chamado")
                restaurar_volume()
                hud(estado="escutando")
            elif VOLUME["ate"] and agora > VOLUME["ate"] and not acordado:
                restaurar_volume()
                if HUD["estado"] == "ouvindo":
                    hud(estado="escutando")
            if AVISOS and HUD["estado"] == "escutando" and not acordado:  # aviso da própria Torre (bateria do fone)
                mic.stdout.close(); mic.kill()
                falar(AVISOS.pop(0))
                L.vosk_recognizer_reset(rec)
                mic = abrir_mic()
                continue
            if PEDIDOS and HUD["estado"] == "escutando" and not acordado:  # botão FALAR do bate-papo
                PEDIDOS.clear()
                mic.stdout.close(); mic.kill()
                modo_conversa()
                L.vosk_recognizer_reset(rec)
                mic = abrir_mic()
                continue

            if L.vosk_recognizer_accept_waveform(rec, bloco, len(bloco)):
                texto = json.loads(L.vosk_recognizer_result(rec).decode()).get("text", "")
                candidato, vezes = None, 0
                HUD["parcial"] = ""
            else:
                # Resultado parcial: chega enquanto você ainda fala (o final só vem depois de ~0,7 s de silêncio).
                parcial = json.loads(L.vosk_recognizer_partial_result(rec).decode()).get("partial", "")
                HUD["parcial"] = parcial
                pedido = pedido_do(parcial, nome, acordado) if parcial else None
                if pedido is None:
                    continue
                if HUD["estado"] == "escutando":  # ouviu "Torre": abaixa a música já, para entender o pedido
                    hud(estado="ouvindo")
                    abaixar_volume(6)
                palavras = pedido.split()
                if len(palavras) == 1 and palavras[0] in INSTANTANEOS:
                    vezes = vezes + 1 if palavras[0] == candidato else 1
                    candidato = palavras[0]
                    if vezes < LEITURAS_ESTAVEIS:
                        continue
                    texto = parcial  # "Torre, próxima": não precisa esperar o silêncio
                else:
                    candidato, vezes = None, 0
                    continue
            if not texto:
                continue

            print(f"👂 {texto}", flush=True)
            hud(ouviu=texto)
            pedido = pedido_do(texto, nome, acordado)
            if pedido is None:  # conversa, música: não era com a Torre
                continue
            mic.stdout.close(); mic.kill()  # não ouvir a própria voz
            candidato, vezes = None, 0
            terminal("", "ouviu", f"“{texto}”")
            hud(estado="pensando", nivel=0, parcial="")
            if pedido:
                resultado = responder(pedido)
                if resultado == "conversa":
                    modo_conversa()
                    resultado = "ok"
            else:
                terminal("TORRE", "info", "na escuta — pode falar o pedido (7 s)")
                falar("Pois não?", manter_baixo=True)
                resultado = "repetir"
            if resultado == "sair":
                SAIDA["motivo"] = "pedido de voz (“fechar”)"
                if mpv("get_property", "pid") is not None:
                    mpv("quit")  # fecha a música também
                hud(estado="desligado", fechar=True)  # o cockpit vê isso e fecha a própria janela
                time.sleep(2)
                return "sair"
            if resultado == "reiniciar":
                hud(estado="reiniciando")
                time.sleep(0.8)
                return "reiniciar"
            if resultado == "repetir":  # espera o pedido sem precisar dizer "Torre" de novo
                acordado_ate = time.time() + 7
                hud(estado="aguardando")
            else:
                acordado_ate = 0.0
                restaurar_volume()
            L.vosk_recognizer_reset(rec)
            mic = abrir_mic()
    except KeyboardInterrupt:
        SAIDA["motivo"] = "Ctrl+C no terminal"
    finally:
        mic.kill()
        restaurar_volume()


# ------------------------------------------------------------ treino (IA × IA)
# Duas personas do Gemini conversam em voz alta: a Torre faz um tour curto por ela mesma e o Inspetor sugere
# melhorias. No fim, as melhores ideias ficam anotadas em treino/AAAA-MM-DD-HHMM.md.
TREINO = AQUI / "treino"


def mapa_da_torre():
    """O que as duas IAs sabem da Torre: o LEIA-ME (sem IPs nem e-mails) e as funções do jarvis.py.
    Nada do config.json (chaves, senhas, PIN) vai junto."""
    leia = (AQUI / "LEIA-ME.md").read_text(encoding="utf-8")
    codigo = (AQUI / "jarvis.py").read_text(encoding="utf-8")
    funcoes = re.findall(r'^def (\w+)\(.*?\):\n(?:    """([^\n]*))?', codigo, re.M)
    linhas = [f"- {nome}: {doc.replace(chr(34) * 3, '').strip()}" if doc else f"- {nome}" for nome, doc in funcoes]
    mapa = f"LEIA-ME da Torre:\n{leia}\n\nFunções do jarvis.py ({len(linhas)} no total):\n" + "\n".join(linhas)
    mapa = re.sub(r"\b\d{1,3}(\.\d{1,3}){3}\b", "<IP>", mapa)
    return re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<e-mail>", mapa)


PERSONAS = {
    "Torre": ("Você é a Torre, a assistente de voz local deste PC, e está guiando um TOUR INTERNO curto por você "
              "mesma para o Inspetor. Use SÓ o que está no mapa abaixo: não invente peças nem defeitos. Cada fala sua "
              "mostra UMA parte diferente (escolha as mais interessantes: como escuta, como fala, música, cockpit, "
              "fone, modo conversa, bom dia), diz qual peça faz o trabalho por dentro e admite um ponto fraco que o "
              "mapa confirma. Na fala 1, comece com boas-vindas em poucas palavras. Se o Inspetor perguntou algo, "
              "comece respondendo em poucas palavras com base no mapa (se o mapa não diz, admita que não sabe). Só "
              "na última fala, depois de mostrar a parte, despeça-se em poucas palavras."),
    "Inspetor": ("Você é o Inspetor, engenheiro de assistentes de voz, direto, prático e bem-humorado. Você ouve o "
                 "tour da Torre e, a cada fala, dá UMA sugestão concreta para a parte que ela acabou de mostrar, de "
                 "preferência uma que resolva o ponto fraco que ela admitiu. Antes de sugerir, confira no mapa: "
                 "NUNCA sugira o que a Torre já tem, e nada tecnicamente errado. Regras do dono: o PC tem 7 GB de RAM, "
                 "tudo precisa ser grátis e rodar local (a única nuvem é o Gemini grátis do modo conversa), e "
                 "melhorias pequenas valem mais que reformas grandes. Pode terminar com uma pergunta curta."),
}
# Para o treino vale um modelo que pensa mais: a próxima fala é pensada enquanto a anterior está tocando.
MODELO_TREINO = "gemini-3.5-flash"
VOZ_GRAVE = 0.86  # o Inspetor fala com o mesmo Piper, com o tom mais grave (ffmpeg)


def falar_treino(texto, quem):
    """Fala uma linha do treino; o Inspetor sai mais grave para dar para distinguir as duas vozes."""
    if SO_TEXTO:
        return
    try:
        wav = VOZ.gerar(texto)
    except OSError:
        wav = None
    if not wav or not Path(wav).exists():
        wav = tempfile.mktemp(suffix=".wav")
        subprocess.run(PIPER + ["--output_file", wav], input=texto.encode(), capture_output=True)
    if quem == "Inspetor":
        taxa = json.loads((MOD / "voz" / "pt_BR-faber-medium.onnx.json").read_text())["audio"]["sample_rate"]
        grave = wav + ".grave.wav"
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", wav, "-af",
                            f"asetrate={taxa * VOZ_GRAVE:.0f},aresample={taxa},atempo={1.05 / VOZ_GRAVE:.3f}", grave],
                           capture_output=True)
        if r.returncode == 0:
            Path(wav).unlink(missing_ok=True)
            wav = grave
    subprocess.run(["pw-play", f"--volume={PREFS['voz'] / 100:.2f}", wav], capture_output=True)
    Path(wav).unlink(missing_ok=True)


def fala_do_treino(quem, falas, n, total):
    """Pede ao Gemini a próxima fala de `quem`, vendo a conversa do ponto de vista dele."""
    instrucao = (f"{PERSONAS[quem]}\n\nEsta é a sua fala {n} de {total}. A conversa vai ser lida em voz alta: "
                 "português do Brasil, no máximo 2 frases curtas, sem markdown, sem listas, sem emojis, sem seu nome "
                 f"no começo.\n\n{mapa_da_torre()}")
    conteudos = [{"role": "user", "parts": [{"text": "(começa o tour interno da Torre)"}]}]
    for autor, texto in falas:
        papel = "model" if autor == quem else "user"
        linha = texto if autor == quem else f"{autor.upper()}: {texto}"
        if conteudos[-1]["role"] == papel:
            conteudos[-1]["parts"][0]["text"] += "\n\n" + linha
        else:
            conteudos.append({"role": papel, "parts": [{"text": linha}]})
    if conteudos[-1]["role"] == "model":
        conteudos.append({"role": "user", "parts": [{"text": "(continue)"}]})
    modelo = CONF.get("conversa", {}).get("modelo_treino") or MODELO_TREINO
    cand = (chamar_gemini(conteudos, instrucao, ferramentas=False, modelo=modelo).get("candidates") or [{}])[0]
    texto = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []) if not p.get("thought"))
    texto = re.sub(r"^\s*(TORRE|INSPETOR)\s*:\s*", "", texto.strip(), flags=re.I)
    return re.sub(r"[*#_`]", "", texto).strip()


def melhorias_do_treino(falas):
    conversa = "\n".join(f"{autor.upper()}: {texto}" for autor, texto in falas)
    instrucao = ("Você é um revisor técnico exigente. Transforme a conversa abaixo em melhorias práticas para a "
                 "Torre. Confira cada ideia contra o mapa da Torre: DESCARTE o que ela já tem, o que estiver "
                 "tecnicamente errado e o que não for grátis e local. Pode trocar uma ideia fraca por uma melhor que "
                 "resolva o mesmo ponto fraco. Devolva JSON: "
                 '{"melhorias": [{"titulo": "...", "porque": "...", "como": "...", "onde": "função ou arquivo", '
                 '"esforco": "pequeno|médio|grande"}]} com no máximo 3 itens, do mais útil e barato para o menos, '
                 f"em português do Brasil, cada campo com no máximo 1 frase.\n\n{mapa_da_torre()}")
    modelo = CONF.get("conversa", {}).get("modelo_treino") or MODELO_TREINO
    r = chamar_gemini([{"role": "user", "parts": [{"text": conversa}]}], instrucao, ferramentas=False,
                      config={"responseMimeType": "application/json"}, modelo=modelo)
    partes = ((r.get("candidates") or [{}])[0].get("content") or {}).get("parts", [])
    texto = "".join(p.get("text", "") for p in partes if not p.get("thought"))
    try:
        return json.loads(texto).get("melhorias", [])[:3]
    except (json.JSONDecodeError, AttributeError):
        return []


def treino(total=6):
    if not CONF.get("conversa", {}).get("chave_gemini", "").strip():
        terminal("TREINO", "erro", "falta a chave do Gemini (config.json → conversa → chave_gemini)")
        return
    inicio = datetime.now()
    terminal("TREINO", "info", f"Torre × Inspetor: tour interno em {total} falas")
    abaixar_volume()
    falas, voz = [], None
    try:
        for i in range(total):
            quem = "Torre" if i % 2 == 0 else "Inspetor"
            texto = fala_do_treino(quem, falas, i // 2 + 1, (total + 1 - i % 2) // 2)
            falas.append((quem, texto))
            if voz:
                voz.join()  # a próxima fala já foi pensada enquanto a anterior tocava
            terminal(quem, "ok" if quem == "Torre" else "ouviu", texto)
            voz = threading.Thread(target=falar_treino, args=(texto, quem))
            voz.start()
        terminal("TREINO", "info", "anotando as melhorias…")
        melhorias = melhorias_do_treino(falas)
        if voz:
            voz.join()
    except Exception as erro:
        if voz:
            voz.join()
        terminal("TREINO", "erro", erro_gemini(erro)[0])
        restaurar_volume()
        return
    TREINO.mkdir(exist_ok=True)
    arquivo = TREINO / f"{inicio:%Y-%m-%d-%H%M}.md"
    linhas = [f"# Treino da Torre — {inicio:%d/%m/%Y %H:%M}", "",
              f"Torre × Inspetor, {total} falas, modelo {CONF['conversa'].get('modelo_treino') or MODELO_TREINO} "
              "(com reservas). Ideias de IA: conferir antes de fazer.", "", "## Conversa", ""]
    linhas += [f"**{autor}:** {texto}  " for autor, texto in falas]
    linhas += ["", "## Melhorias sugeridas", ""]
    linhas += [f"{n}. **{m.get('titulo', '')}** ({m.get('esforco', '?')}) — {m.get('porque', '')} "
               f"Como: {m.get('como', '')} Onde: `{m.get('onde', '?')}`"
               for n, m in enumerate(melhorias, 1)] or ["(o Gemini não devolveu a lista)"]
    arquivo.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    for n, m in enumerate(melhorias, 1):
        terminal("MELHORIA", "ok", f"{n}. {m.get('titulo', '')} ({m.get('esforco', '?')})")
    terminal("TREINO", "ok", f"salvo em treino/{arquivo.name}")
    if melhorias:
        falar(f"Treino concluído. Anotei {len(melhorias)} melhorias. A primeira: {melhorias[0].get('titulo', '')}.")
    restaurar_volume()


# --------------------------------------------------------------- main
def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    cmd = args[0] if args else "ouvir"
    if cmd == "ouvir":
        iniciar_registro(reinicio="--reinicio" in sys.argv)
        if ouvir() == "reiniciar":
            # Recomeça o próprio programa no mesmo terminal (relê o código e o config.json). Não abre outro cockpit:
            # o que já está aberto reconecta sozinho. A música (mpv) segue tocando e a Torre volta a controlar.
            sys.stdout.flush()
            registrar("↻ reiniciando (pedido de voz)")
            opcoes = [a for a in sys.argv[1:] if a.startswith("--") and a not in ("--nao-abrir", "--reinicio")]
            os.execv(sys.executable, [sys.executable, str(AQUI / "jarvis.py"), "ouvir", "--nao-abrir", "--reinicio",
                                      *opcoes])
    elif cmd == "bom-dia":
        hoje = date.today().isoformat()
        estado = json.loads(ESTADO.read_text()) if ESTADO.exists() else {}
        if "--uma-vez" in sys.argv and (estado.get("bom_dia") == hoje or not CONF.get("bom_dia_automatico")):
            return  # já falou hoje (ou o automático está desligado)
        falar(bom_dia())
        ESTADO.write_text(json.dumps({**estado, "bom_dia": hoje}))
    elif cmd == "falar":
        falar(" ".join(args[1:]) or "Olá!")
    elif cmd == "treino":
        treino(int(args[1]) if len(args) > 1 and args[1].isdigit() else 6)
    elif cmd in ("clima", "remada", "emails", "hora"):
        falar(seguro({"clima": clima, "remada": remada, "emails": emails, "hora": hora}[cmd]))
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
