#!/usr/bin/env python3
"""Diário da Torre: à meia-noite manda por e-mail o que você fez no dia que acabou: os pedidos que fez ao Claude,
as conversas, os projetos em que mexeu e prints do código que mudou. Na virada de domingo para segunda manda
também o balanço da semana, com gráficos. Sai da conta da própria Torre (config.json → envio), como os outros.

De onde vêm os dados (tudo deste PC, nada sai daqui a não ser o e-mail):
  · pedidos e conversas: o histórico do Claude Code em ~/.claude/projects (só o que VOCÊ escreveu);
  · código: a Torre guarda uma "foto" dos arquivos de código da pasta Mello toda meia-noite e compara com a da
    noite anterior; enquanto não há foto de véspera, usa as edições registradas nas conversas.

Uso:
  python3 diario.py                         o automático (o agendamento roda isto à meia-noite)
  python3 diario.py --previa [AAAA-MM-DD]   monta o e-mail do dia (padrão: hoje) e salva o HTML, sem enviar
  python3 diario.py --previa-semana [DIA]   idem, para a semana (segunda a domingo) que contém DIA
     … --enviar                             junto com uma prévia: manda de verdade (não mexe no automático)
     … --saida ARQUIVO.html                 onde salvar a prévia (padrão: .diario/previa-….html)
  python3 diario.py --foto                  só tira a foto dos arquivos (ponto de partida da comparação)
"""
import base64
import difflib
import email.message
import email.utils
import html
import io
import json
import os
import re
import shutil
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, time as hora_do_dia, timedelta
from pathlib import Path

AQUI = Path(__file__).resolve().parent
MELLO = AQUI.parent
DIARIO = AQUI / ".diario"
FOTO = DIARIO / "foto"
FOTO_INFO = DIARIO / "foto.json"
DIAS = DIARIO / "dias"
PRINTS = DIARIO / "prints"
ESTADO = DIARIO / "estado.json"
LOG = DIARIO / "diario.log"
CONVERSAS = Path.home() / ".claude" / "projects"
FONTES = Path("/usr/share/fonts/truetype/dejavu")

EXT = {".py", ".js", ".mjs", ".ts", ".html", ".css", ".java", ".kt", ".md", ".sh", ".xml", ".sql", ".desktop",
       ".yml", ".yaml", ".c", ".h", ".go", ".rs"}
PULAR = {"node_modules", "__pycache__", "target", "build", "dist", "venv", ".venv", "modelos", "site-packages"}
NOME_SECRETO = re.compile(r"(?i)senha|secret|token|credential|password|\.env|id_rsa|\.pem$|\.key$")
SEGREDOS = [  # o que nunca vai num e-mail, mesmo dentro de um print de código
    (re.compile(r"AIza[0-9A-Za-z_\-]{20,}"), "AIza•••"),
    (re.compile(r"""(?i)((?:senha|password|passwd|api[_-]?key|token|secret|chave)[\w\-]*["']?\s*[:=]\s*)(["'])([^"'\n]{6,})\2"""),
     r"\1\2•••\2"),
]
NOMES = {"jarvis": "Torre", "renda-hospedagem": "Renda de hospedagem", "xadrez-sumula": "Súmula (xadrez)",
         "quebra-cabeca-15": "Quinze", "viagem-da-musica": "Viagem da música", "pokemon-app": "Pokémon GO",
         "central-projetos": "Central de Projetos", "receita-quiz": "Missão Receita", "one-piece-catalogo": "One Piece",
         "fisica-app": "Laboratório de Física", "loop-agente": "Loop agente", "plataforma-panico": "Plataforma Pânico",
         "canion-de-brinquedo": "Cânion de Brinquedo", "rato-fujao": "Rato Fujão", "rastro-neon": "Rastro Neon",
         "inspetor-publico": "Live Inspector", "categorizador": "Categorizador", "fic-lucy": "Fic da Lucy",
         "levar-ambiente": "Levar ambiente", "atalhos": "Atalhos", ".claude": "Mods do Claude",
         "hud-modo-jogo": "HUD modo jogo", "customer-api": "Customer API"}
SEMANA = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
CURTO = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]

VERDE, AMBAR, CINZA, TINTA = "#3d8b37", "#e0a12b", "#6b7464", "#22261f"
SERIE = "#008a17"  # cor única dos gráficos (paleta validada, verde)


def log(msg):
    DIARIO.mkdir(exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%d/%m %H:%M:%S} {msg}\n")
    print(msg, flush=True)


def ler_json(caminho, padrao):
    try:
        return json.loads(Path(caminho).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return padrao


def gravar_json(caminho, dados):
    Path(caminho).parent.mkdir(parents=True, exist_ok=True)
    Path(caminho).write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")


def sem_segredos(texto):
    for padrao, troca in SEGREDOS:
        texto = padrao.sub(troca, texto)
    return texto


def num(n):
    return f"{n:,}".replace(",", ".")


def plural(n, um, varios):
    return f"{num(n)} {um if n == 1 else varios}"


def lista_e(itens):
    itens = list(itens)
    return itens[0] if len(itens) == 1 else ", ".join(itens[:-1]) + " e " + itens[-1] if itens else ""


# ------------------------------------------------------------ arquivos de código e a "foto"
def codigo_ok(rel):
    partes = rel.split("/")
    if Path(rel).suffix.lower() not in EXT or NOME_SECRETO.search(partes[-1]):
        return False
    return not any(p in PULAR or (p.startswith(".") and p != ".claude") for p in partes[:-1])


def projeto_de(rel):
    partes = rel.split("/")
    if len(partes) == 1:
        return "Mello (raiz)"
    return NOMES.get(partes[0], partes[0].replace("-", " ").replace("_", " ").capitalize())


def arquivos_de_codigo():
    achados = {}
    for raiz, dirs, arqs in os.walk(MELLO):
        dirs[:] = sorted(d for d in dirs if d not in PULAR and (not d.startswith(".") or d == ".claude"))
        for a in arqs:
            p = Path(raiz) / a
            rel = p.relative_to(MELLO).as_posix()
            try:
                if codigo_ok(rel) and not p.is_symlink() and p.stat().st_size <= 400_000:
                    achados[rel] = p
            except OSError:
                pass
    return achados


def ler(p):
    try:
        return Path(p).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def diff_linhas(velho, novo, com_numeros=True):
    """Diferença linha a linha: [(tipo, nº da linha no arquivo novo, texto)], tipo + - espaço, ou @ entre trechos."""
    saida, mais, menos, n = [], 0, 0, 0
    for k, linha in enumerate(difflib.unified_diff(velho, novo, lineterm="", n=2)):
        if k < 2:  # cabeçalhos --- e +++
            continue
        if linha.startswith("@@"):
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", linha)
            n = int(m.group(1)) if m else 0
            saida.append(("@", None, ""))
            continue
        tipo, texto = linha[:1], linha[1:]
        if tipo == "+":
            saida.append(("+", n if com_numeros else None, texto))
            n, mais = n + 1, mais + 1
        elif tipo == "-":
            saida.append(("-", None, texto))
            menos += 1
        else:
            saida.append((" ", n if com_numeros else None, texto))
            n += 1
    return saida, mais, menos


def comparar_com_foto():
    """O que mudou nos arquivos de código desde a última foto (None se ainda não há foto)."""
    if not FOTO_INFO.exists():
        return None
    atuais = arquivos_de_codigo()
    antigos = {p.relative_to(FOTO).as_posix() for p in FOTO.rglob("*") if p.is_file()}
    mudancas = []
    for rel, p in atuais.items():
        novo = ler(p)
        if rel in antigos:
            velho = ler(FOTO / rel)
            if velho == novo:
                continue
            linhas, mais, menos = diff_linhas(velho.splitlines(), novo.splitlines())
            if mais or menos:
                mudancas.append({"arquivo": rel, "mais": mais, "menos": menos, "linhas": linhas, "novo": False})
        else:
            nl = novo.splitlines()
            mudancas.append({"arquivo": rel, "mais": len(nl), "menos": 0, "novo": True,
                             "linhas": [("+", i + 1, t) for i, t in enumerate(nl[:3000])]})
    for rel in sorted(antigos - set(atuais)):
        mudancas.append({"arquivo": rel, "mais": 0, "menos": len(ler(FOTO / rel).splitlines()), "linhas": [],
                         "apagado": True})
    return mudancas


def tirar_foto():
    atuais = arquivos_de_codigo()
    nova = DIARIO / "foto.nova"
    shutil.rmtree(nova, ignore_errors=True)
    for rel, p in atuais.items():
        destino = nova / rel
        destino.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(p, destino)
        except OSError:
            pass
    shutil.rmtree(FOTO, ignore_errors=True)
    nova.rename(FOTO)
    gravar_json(FOTO_INFO, {"quando": datetime.now().isoformat(timespec="seconds"), "arquivos": len(atuais)})
    return len(atuais)


# ------------------------------------------------------------ conversas com o Claude Code
def _texto_do_pedido(conteudo):
    if isinstance(conteudo, str):
        texto = conteudo
    elif isinstance(conteudo, list):
        texto = "\n".join(p.get("text", "") for p in conteudo if isinstance(p, dict) and p.get("type") == "text")
    else:
        return ""
    texto = re.sub(r"<pasted_content[^>]*>.*?</pasted_content[^>]*>", " [texto colado] ", texto, flags=re.S)
    texto = re.sub(r"<([a-z][\w-]*)(\s[^>]*)?>.*?</\1>", " ", texto, flags=re.S)  # avisos do sistema entre <tags>
    texto = re.sub(r"^\[[^\]\n]*\]\s*$", "", texto, flags=re.M)  # avisos entre colchetes
    texto = " ".join(texto.split())
    if not texto or texto.startswith(("<", "Caveat:", "This session is being continued")):
        return ""
    return sem_segredos(texto)


TIPO_DA_LINHA = re.compile(r'"type":\s*"(user|assistant)"')


def ler_conversas(dia_ini, dia_fim):
    """Conversas do Claude Code com algo entre dia_ini e dia_fim: {id: {titulo, pedidos, edicoes}}."""
    sessoes = {}
    if not CONVERSAS.is_dir():
        return sessoes
    for arq in CONVERSAS.glob("*/*.jsonl"):
        try:
            if date.fromtimestamp(arq.stat().st_mtime) < dia_ini:
                continue
        except OSError:
            continue
        titulo, pedidos, edicoes = "", [], []
        try:
            f = open(arq, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with f:
            for linha in f:
                if '"custom-title"' in linha:
                    try:
                        titulo = json.loads(linha).get("customTitle") or titulo
                    except ValueError:
                        pass
                    continue
                tipo = TIPO_DA_LINHA.search(linha)
                eh_user, eh_assist = bool(tipo and tipo.group(1) == "user"), bool(tipo and tipo.group(1) == "assistant")
                if not (eh_user or eh_assist) or (eh_assist and '"tool_use"' not in linha):
                    continue
                try:
                    d = json.loads(linha)
                except ValueError:
                    continue
                if d.get("isSidechain") or d.get("type") not in ("user", "assistant"):
                    continue
                try:
                    quando = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
                except (KeyError, ValueError, AttributeError):
                    continue
                if not dia_ini <= quando.date() <= dia_fim:
                    continue
                if d["type"] == "user":
                    if d.get("isMeta") or d.get("isCompactSummary") or d.get("userType") not in (None, "external"):
                        continue
                    texto = _texto_do_pedido(d.get("message", {}).get("content"))
                    if texto:
                        pedidos.append((quando, texto, d.get("cwd") or ""))
                    continue
                for p in d.get("message", {}).get("content") or []:
                    if not (isinstance(p, dict) and p.get("type") == "tool_use"):
                        continue
                    ent = p.get("input") or {}
                    if p.get("name") == "Edit":
                        edicoes.append((quando, ent.get("file_path", ""), ent.get("old_string", ""), ent.get("new_string", ""), False))
                    elif p.get("name") == "Write":
                        edicoes.append((quando, ent.get("file_path", ""), "", ent.get("content", ""), True))
                    elif p.get("name") == "MultiEdit":
                        for e in ent.get("edits") or []:
                            edicoes.append((quando, ent.get("file_path", ""), e.get("old_string", ""), e.get("new_string", ""), False))
        if pedidos or edicoes:
            sessoes[arq.stem] = {"titulo": titulo, "pedidos": pedidos, "edicoes": edicoes}
    return sessoes


def _relativo(caminho):
    try:
        return Path(caminho).resolve().relative_to(MELLO).as_posix()
    except (ValueError, OSError):
        return None


def mudancas_das_conversas(sessoes):
    """Quando não há foto da véspera: o código que mudou, tirado das edições (Edit/Write) das conversas."""
    por_arquivo = defaultdict(list)
    for s in sessoes.values():
        for quando, caminho, velho, novo, inteiro in s["edicoes"]:
            rel = _relativo(caminho)
            if rel and codigo_ok(rel):
                por_arquivo[rel].append((velho, novo, inteiro))
    mudancas = []
    for rel, edicoes in por_arquivo.items():
        mais = menos = 0
        melhor, melhor_mais, novo_arquivo = [], -1, False
        for velho, novo, inteiro in edicoes:
            if inteiro:
                nl = novo.splitlines()
                linhas, m, r = [("+", i + 1, t) for i, t in enumerate(nl[:3000])], len(nl), 0
            else:
                linhas, m, r = diff_linhas(velho.splitlines(), novo.splitlines(), com_numeros=False)
            mais, menos = mais + m, menos + r
            if m > melhor_mais:
                melhor, melhor_mais, novo_arquivo = linhas, m, inteiro
        mudancas.append({"arquivo": rel, "mais": mais, "menos": menos, "linhas": melhor, "novo": novo_arquivo})
    return mudancas


# ------------------------------------------------------------ resumo de um dia
def importante(texto):
    return len(texto.split()) >= 4 or len(texto) >= 25


def resumo_do_dia(dia, mudancas=None):
    sessoes = ler_conversas(dia, dia)
    fonte = "foto"
    if mudancas is None:
        mudancas, fonte = mudancas_das_conversas(sessoes), "conversas"
    projetos = {}
    for m in mudancas:
        p = projetos.setdefault(projeto_de(m["arquivo"]), {"mais": 0, "menos": 0, "arquivos": 0})
        p["mais"] += m["mais"]
        p["menos"] += m["menos"]
        p["arquivos"] += 1
    conversas = []
    for sid, s in sessoes.items():
        if not s["pedidos"]:
            continue
        pedidos = sorted(s["pedidos"])
        pastas = Counter()
        for _, _, cwd in pedidos:
            rel = _relativo(cwd) if cwd else None
            pastas["outra pasta" if rel is None else "Mello" if rel == "." else projeto_de(rel + "/x")] += 1
        mexidos = []
        for _, caminho, *_ in s["edicoes"]:
            rel = _relativo(caminho)
            if rel and codigo_ok(rel) and rel not in mexidos:
                mexidos.append(rel)
        projs = [p for p, _ in Counter(projeto_de(r) for r in mexidos).most_common()] or \
                [p for p, _ in pastas.most_common() if p not in ("Mello", "outra pasta")] or [pastas.most_common(1)[0][0]]
        bons = [p for p in pedidos if importante(p[1])]
        escolhidos = sorted(set(bons[:1] + sorted(bons[1:], key=lambda p: -len(p[1]))[:4])) or pedidos[:2]
        conversas.append({"titulo": s["titulo"] or pedidos[0][1][:60], "pedidos": len(pedidos),
                          "inicio": f"{pedidos[0][0]:%H:%M}", "fim": f"{pedidos[-1][0]:%H:%M}", "projetos": projs[:3],
                          "arquivos": mexidos[:8], "destaques": [(f"{q:%H:%M}", t) for q, t, _ in escolhidos],
                          "outros": len(pedidos) - len(escolhidos)})
    conversas.sort(key=lambda c: c["inicio"])
    horas = sorted(q for s in sessoes.values() for q, _, _ in s["pedidos"])
    return {"dia": dia.isoformat(), "pedidos": len(horas), "conversas": conversas, "projetos": projetos,
            "inicio": f"{horas[0]:%H:%M}" if horas else "", "fim": f"{horas[-1]:%H:%M}" if horas else "",
            "fonte": fonte, "candidatos": escolher_prints(mudancas)}


def escolher_trecho(linhas, maximo=26):
    blocos, atual = [], []
    for l in linhas:
        if l[0] == "@":
            if atual:
                blocos.append(atual)
            atual = []
        else:
            atual.append(l)
    if atual:
        blocos.append(atual)
    if not blocos:
        return []
    i = max(range(len(blocos)), key=lambda k: sum(1 for l in blocos[k] if l[0] == "+" and l[2].strip()))
    saida = []
    for b in blocos[i:]:
        if saida:
            saida.append(("@", None, ""))
        saida.extend(b)
        if len(saida) >= maximo:
            break
    saida = saida[:maximo]
    while saida and (saida[-1][0] == "@" or not saida[-1][2].strip()):
        saida.pop()
    return saida


INICIO_DE_CODIGO = re.compile(r"^\s*(async def |def |class |function |const \w+ = (async )?\(|public |private |<script)")


def trecho_interessante(m):
    """Arquivo novo: começa na primeira função (e não no cabeçalho e nos imports)."""
    linhas = m["linhas"]
    if m.get("novo"):
        k = next((i for i, l in enumerate(linhas) if i > 0 and INICIO_DE_CODIGO.match(l[2])), 0)
        linhas = linhas[k:]
    return escolher_trecho(linhas)


def escolher_prints(mudancas, n=6):
    boas = [m for m in mudancas if not m.get("apagado") and m["mais"] > 0 and m["linhas"]]
    boas.sort(key=lambda m: (m["arquivo"].endswith(".md"), -m["mais"]))
    escolhidas, por_projeto = [], Counter()
    for m in boas:
        p = projeto_de(m["arquivo"])
        if por_projeto[p] < 3:
            escolhidas.append(m)
            por_projeto[p] += 1
        if len(escolhidas) == n:
            break
    return [{"arquivo": m["arquivo"], "projeto": projeto_de(m["arquivo"]), "mais": m["mais"], "menos": m["menos"],
             "novo": m.get("novo", False), "linhas": trecho_interessante(m)} for m in escolhidas]


# ------------------------------------------------------------ imagens (prints de código e gráficos)
def _fonte(nome, tamanho):
    from PIL import ImageFont
    return ImageFont.truetype(str(FONTES / nome), tamanho)


def _png(img, cores=None):
    if cores:
        img = img.quantize(colors=cores, method=2)
    saida = io.BytesIO()
    img.save(saida, "PNG", optimize=True)
    return saida.getvalue()


def print_de_codigo(c, colunas=74):
    """Um "print" do trecho de código: janela escura de editor, linhas novas em verde e apagadas em vermelho."""
    from PIL import Image, ImageDraw
    E = 2  # escala (imagem nítida em tela boa)
    mono, mono_b = _fonte("DejaVuSansMono.ttf", 13 * E), _fonte("DejaVuSansMono-Bold.ttf", 12 * E)
    larg_c, alt_l = mono.getlength("M"), 19 * E
    pad, calha, barra = 14 * E, 6, 32 * E
    linhas = c["linhas"] or [(" ", None, "")]
    W = int(pad * 2 + (calha + 2 + colunas) * larg_c)
    H = barra + 10 * E + alt_l * len(linhas) + 12 * E
    img = Image.new("RGB", (W, H), "#0f1411")
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, barra], fill="#1b231e")
    for k, cor in enumerate(("#ff5f57", "#febc2e", "#28c840")):
        cx = pad + 6 * E + k * 18 * E
        d.ellipse([cx - 5 * E, barra // 2 - 5 * E, cx + 5 * E, barra // 2 + 5 * E], fill=cor)
    placar = f"+{c['mais']}" + (f"  −{c['menos']}" if c["menos"] else "")
    larg_placar = mono_b.getlength(placar)
    titulo = c["arquivo"] + ("  · novo" if c.get("novo") else "")
    caber = int((W - pad * 2 - 60 * E - larg_placar - 16 * E) / mono_b.getlength("M"))
    if len(titulo) > caber:
        titulo = "…" + titulo[-(caber - 1):]
    d.text((pad + 60 * E, barra // 2), titulo, font=mono_b, fill="#cfd8cc", anchor="lm")
    x = W - pad - larg_placar
    mais_txt = f"+{c['mais']}"
    d.text((x, barra // 2), mais_txt, font=mono_b, fill="#7ee787", anchor="lm")
    if c["menos"]:
        d.text((x + mono_b.getlength(mais_txt + "  "), barra // 2), f"−{c['menos']}", font=mono_b, fill="#ff7b72", anchor="lm")
    y = barra + 10 * E
    for tipo, n, texto in linhas:
        if tipo == "+":
            d.rectangle([0, y, W, y + alt_l], fill="#14301b")
            cor, sinal = "#d7f7cc", "+"
        elif tipo == "-":
            d.rectangle([0, y, W, y + alt_l], fill="#3a1a17")
            cor, sinal = "#ffcfc8", "−"
        elif tipo == "@":
            cor, sinal, texto = "#4d5c50", " ", "⋯"
        else:
            cor, sinal = "#9fb09a", " "
        texto = sem_segredos(texto.replace("\t", "    "))
        texto = "".join("◆" if ord(ch) >= 0x1F000 else ch for ch in texto)
        if len(texto) > colunas:
            texto = texto[:colunas - 1] + "…"
        meio = y + alt_l // 2
        if n is not None:
            d.text((pad + (calha - 1) * larg_c, meio), str(n), font=mono, fill="#4d5c50", anchor="rm")
        d.text((pad + calha * larg_c, meio), sinal, font=mono, fill=cor, anchor="lm")
        d.text((pad + (calha + 2) * larg_c, meio), texto, font=mono, fill=cor, anchor="lm")
        y += alt_l
    return _png(img, cores=96)


def _escala_boa(maximo, marcas=4):
    if maximo <= 0:
        return 1, [0, 1]
    bruto = maximo / marcas
    potencia = 10 ** len(str(int(bruto))) / 10
    passo = next(m * potencia for m in (1, 2, 2.5, 5, 10) if m * potencia >= bruto)
    passo = max(1, int(passo))
    topo = passo * -(-maximo // passo)
    return topo, list(range(0, int(topo) + 1, passo))


def grafico_colunas(titulo, subtitulo, rotulos, valores):
    """Colunas de uma série só (um valor por dia). 400 px de largura, desenhado a 3x."""
    from PIL import Image, ImageDraw
    E, W, H = 3, 400, 236
    img = Image.new("RGB", (W * E, H * E), "#ffffff")
    d = ImageDraw.Draw(img)
    f_tit, f_sub, f_eixo, f_val = (_fonte("DejaVuSans-Bold.ttf", 13 * E), _fonte("DejaVuSans.ttf", 11 * E),
                                   _fonte("DejaVuSans.ttf", 10 * E), _fonte("DejaVuSans-Bold.ttf", 11 * E))
    d.text((16 * E, 12 * E), titulo, font=f_tit, fill="#191919")
    d.text((16 * E, 32 * E), subtitulo, font=f_sub, fill="#666666")
    esq, dir_, topo_, base = 46, W - 16, 70, H - 30
    topo, marcas = _escala_boa(max(valores))
    for m in marcas:
        y = base - (base - topo_) * m / topo
        d.line([(esq * E, y * E), (dir_ * E, y * E)], fill="#e6e6e6" if m else "#c8c8c8", width=E)
        d.text(((esq - 8) * E, y * E), num(m), font=f_eixo, fill="#666666", anchor="rm")
    faixa = (dir_ - esq) / len(valores)
    larg = min(24, faixa * 0.55)
    i_max = max(range(len(valores)), key=lambda k: valores[k])
    for k, (rot, v) in enumerate(zip(rotulos, valores)):
        cx = esq + faixa * (k + 0.5)
        if v > 0:
            y = base - (base - topo_) * v / topo
            caixa = [(cx - larg / 2) * E, y * E, (cx + larg / 2) * E, base * E]
            d.rounded_rectangle(caixa, radius=min(4 * E, int((base - y) * E / 2)), fill=SERIE,
                                corners=(True, True, False, False))
            if k == i_max:
                d.text((cx * E, (y - 6) * E), num(v), font=f_val, fill="#191919", anchor="ms")
        d.text((cx * E, (base + 15) * E), rot, font=f_eixo, fill="#191919" if v else "#999999", anchor="ms")
    return _png(img)


def grafico_barras(titulo, subtitulo, nomes, valores):
    """Barras deitadas de uma série só (um valor por projeto), valor na ponta."""
    from PIL import Image, ImageDraw
    E, W = 3, 400
    H = 66 + 28 * len(nomes) + 14
    img = Image.new("RGB", (W * E, H * E), "#ffffff")
    d = ImageDraw.Draw(img)
    f_tit, f_sub, f_rot, f_val = (_fonte("DejaVuSans-Bold.ttf", 13 * E), _fonte("DejaVuSans.ttf", 11 * E),
                                  _fonte("DejaVuSans.ttf", 11 * E), _fonte("DejaVuSans-Bold.ttf", 11 * E))
    d.text((16 * E, 12 * E), titulo, font=f_tit, fill="#191919")
    d.text((16 * E, 32 * E), subtitulo, font=f_sub, fill="#666666")
    x0, fim = 136, W - 60
    maior = max(valores) or 1
    for k, (nome, v) in enumerate(zip(nomes, valores)):
        meio = 66 + 28 * k + 14
        while f_rot.getlength(nome) > (x0 - 26) * E and len(nome) > 4:
            nome = nome[:-2] + "…"
        d.text((16 * E, meio * E), nome, font=f_rot, fill="#191919", anchor="lm")
        comp = max(2, (fim - x0) * v / maior)
        d.rounded_rectangle([x0 * E, (meio - 8) * E, (x0 + comp) * E, (meio + 8) * E], radius=4 * E, fill=SERIE,
                            corners=(False, True, True, False))
        d.text(((x0 + comp + 6) * E, meio * E), num(v), font=f_val, fill="#191919", anchor="lm")
    d.line([(x0 * E, 60 * E), (x0 * E, (H - 14) * E)], fill="#c8c8c8", width=E)
    return _png(img)


# ------------------------------------------------------------ o e-mail (mesmo visual dos outros da Torre)
def config_envio():
    return ler_json(AQUI / "config.json", {}).get("envio", {})


class Email:
    """Monta o e-mail em duas versões (HTML e texto puro) e guarda as imagens que vão dentro dele."""

    def __init__(self, assunto, abertura, resumo):
        self.assunto, self.abertura, self.resumo = assunto, abertura, resumo
        self.html, self.texto, self.imagens = [], [], []

    def secao(self, titulo):
        self.html.append(f'<tr><td style="padding:14px 32px 8px;"><div style="font:bold 11px/1.2 Arial,Helvetica,'
                         f'sans-serif;letter-spacing:1.6px;color:{CINZA};text-transform:uppercase;border-bottom:1px solid '
                         f'#e4e7df;padding-bottom:7px;">{html.escape(titulo)}</div></td></tr>')
        self.texto += ["", titulo.upper(), "-" * len(titulo)]

    def paragrafo(self, t, pequeno=False):
        estilo = f"font:13px/1.5 Arial,Helvetica,sans-serif;color:#8a9184;" if pequeno else \
            f"font:15px/1.6 Arial,Helvetica,sans-serif;color:{TINTA};"
        self.html.append(f'<tr><td style="padding:2px 32px 12px;{estilo}">{html.escape(t)}</td></tr>')
        self.texto.append(t)

    def numeros(self, pares):
        celulas = "".join(
            f'<td align="center" style="padding:12px 4px;background:#f6f7f3;border:4px solid #ffffff;">'
            f'<div style="font:bold 24px/1.1 Arial,Helvetica,sans-serif;color:{TINTA};">{html.escape(v)}</div>'
            f'<div style="font:11px/1.3 Arial,Helvetica,sans-serif;color:{CINZA};letter-spacing:.5px;padding-top:4px;">'
            f'{html.escape(r)}</div></td>' for v, r in pares)
        self.html.append(f'<tr><td style="padding:4px 28px 10px;"><table role="presentation" width="100%" '
                         f'cellpadding="0" cellspacing="0" border="0"><tr>{celulas}</tr></table></td></tr>')
        self.texto.append(" · ".join(f"{v} {r}" for v, r in pares))

    def conversa(self, c):
        meta = f"{c['inicio']}–{c['fim']} · {plural(c['pedidos'], 'pedido', 'pedidos')}" + \
               (f" · {', '.join(c['projetos'])}" if c["projetos"] else "")
        itens = "".join(
            f'<tr><td valign="top" style="padding:3px 10px 3px 0;font:12px/1.5 \'Courier New\',monospace;color:#8a9184;'
            f'white-space:nowrap;">{h}</td><td style="padding:3px 0;font:14px/1.5 Arial,Helvetica,sans-serif;'
            f'color:{TINTA};">{html.escape(t if len(t) <= 220 else t[:217] + "…")}</td></tr>' for h, t in c["destaques"])
        outros = (f'<div style="font:12px/1.5 Arial,Helvetica,sans-serif;color:#8a9184;padding-top:4px;">'
                  f'+ {plural(c["outros"], "outro pedido", "outros pedidos")}</div>') if c["outros"] else ""
        arquivos = (f'<div style="font:12px/1.5 \'Courier New\',monospace;color:{CINZA};padding-top:6px;">'
                    f'arquivos: {html.escape(", ".join(a.split("/")[-1] for a in c["arquivos"]))}</div>') if c["arquivos"] else ""
        self.html.append(
            f'<tr><td style="padding:4px 32px 14px;"><div style="border-left:3px solid {AMBAR};padding:2px 0 2px 14px;">'
            f'<div style="font:bold 15px/1.4 Arial,Helvetica,sans-serif;color:{TINTA};">{html.escape(c["titulo"])}</div>'
            f'<div style="font:12px/1.5 Arial,Helvetica,sans-serif;color:{CINZA};padding-bottom:6px;">{html.escape(meta)}</div>'
            f'<table role="presentation" cellpadding="0" cellspacing="0" border="0">{itens}</table>{outros}{arquivos}'
            f'</div></td></tr>')
        self.texto += ["", f"■ {c['titulo']}  ({meta})"] + [f"  {h}  {t}" for h, t in c["destaques"]] + \
                      ([f"  + {plural(c['outros'], 'outro pedido', 'outros pedidos')}"] if c["outros"] else []) + \
                      ([f"  arquivos: {', '.join(c['arquivos'])}"] if c["arquivos"] else [])

    def tabela(self, cabecalho, linhas):
        th = "".join(f'<td style="padding:6px 8px;font:bold 11px/1.2 Arial,Helvetica,sans-serif;color:{CINZA};'
                     f'letter-spacing:.8px;text-transform:uppercase;border-bottom:1px solid #d8dcd1;'
                     f'{"text-align:right;" if k else ""}">{html.escape(h)}</td>' for k, h in enumerate(cabecalho))
        corpo = "".join("<tr>" + "".join(
            f'<td style="padding:7px 8px;font:14px/1.4 Arial,Helvetica,sans-serif;color:{TINTA};border-bottom:1px solid '
            f'#eef0ea;{"text-align:right;white-space:nowrap;" if k else ""}">{html.escape(str(v))}</td>'
            for k, v in enumerate(l)) + "</tr>" for l in linhas)
        self.html.append(f'<tr><td style="padding:0 24px 14px;"><table role="presentation" width="100%" cellpadding="0" '
                         f'cellspacing="0" border="0"><tr>{th}</tr>{corpo}</table></td></tr>')
        self.texto += ["  ".join(cabecalho)] + ["  ".join(str(v) for v in l) for l in linhas]

    def imagem(self, png, alt, legenda="", largura=516):
        cid = email.utils.make_msgid(domain="torre")[1:-1]
        self.imagens.append((cid, png))
        leg = (f'<div style="font:12px/1.5 Arial,Helvetica,sans-serif;color:{CINZA};padding:6px 0 0;">'
               f'{html.escape(legenda)}</div>') if legenda else ""
        self.html.append(f'<tr><td style="padding:4px 32px 18px;"><img src="cid:{cid}" width="{largura}" alt="{html.escape(alt)}" '
                         f'style="display:block;width:100%;max-width:{largura}px;height:auto;border:0;border-radius:6px;">'
                         f'{leg}</td></tr>')
        self.texto.append(f"[imagem: {alt}]" + (f" {legenda}" if legenda else ""))

    def pagina(self, rodape):
        nome = config_envio().get("chamar_de", "").strip()
        saudacao = f"Olá, {nome}," if nome else "Olá,"
        return saudacao, f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(self.assunto)}</title></head>
<body style="margin:0;padding:0;background:#eceee8;">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{html.escape(self.resumo)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#eceee8;">
<tr><td align="center" style="padding:28px 12px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
       style="max-width:580px;background:#ffffff;border:1px solid #d8dcd1;border-collapse:collapse;">
<tr><td style="background:#11281b;padding:20px 32px;">
  <span style="font:bold 14px/1 'Courier New',Courier,monospace;letter-spacing:7px;color:#9be37f;">TORRE</span>
  <span style="font:12px/1 Arial,Helvetica,sans-serif;letter-spacing:1px;color:#8ea889;padding-left:12px;">diário</span>
</td></tr>
<tr><td style="height:3px;line-height:3px;font-size:0;background:{AMBAR};">&nbsp;</td></tr>
<tr><td style="padding:30px 32px 6px;font:15px/1.6 Arial,Helvetica,sans-serif;color:{TINTA};">
  <p style="margin:0 0 14px;">{html.escape(saudacao)}</p>
  <p style="margin:0 0 14px;">{html.escape(self.abertura)}</p>
</td></tr>
{"".join(self.html)}
<tr><td style="padding:12px 32px 30px;font:15px/1.6 Arial,Helvetica,sans-serif;color:{TINTA};">
  Atenciosamente,<br><b>Torre</b><br><span style="font-size:13px;color:{CINZA};">Assistente pessoal · Santos</span>
</td></tr>
<tr><td style="padding:16px 32px 22px;border-top:1px solid #e4e7df;font:12px/1.5 Arial,Helvetica,sans-serif;color:#8a9184;">
  {html.escape(rodape)}
</td></tr>
</table></td></tr></table></body></html>"""

    def mensagem(self, rodape):
        saudacao, pagina = self.pagina(rodape)
        msg = email.message.EmailMessage()
        msg["Subject"] = self.assunto
        msg.set_content("\n".join([saudacao, "", self.abertura] + self.texto +
                                  ["", "Atenciosamente,", "Torre", "Assistente pessoal · Santos", "", "—", rodape]))
        msg.add_alternative(pagina, subtype="html")
        parte = msg.get_payload()[1]
        for k, (cid, png) in enumerate(self.imagens, 1):
            parte.add_related(png, "image", "png", cid=f"<{cid}>", filename=f"torre-{k}.png", disposition="inline")
        return msg

    def previa(self, rodape):
        """O HTML com as imagens embutidas (para abrir no navegador)."""
        pagina = self.pagina(rodape)[1]
        for cid, png in self.imagens:
            pagina = pagina.replace(f"cid:{cid}", "data:image/png;base64," + base64.b64encode(png).decode())
        return pagina


RODAPE = ("Diário automático da Torre: todo dia à meia-noite, sobre o dia que acabou; na virada de domingo para "
          "segunda vai também o balanço da semana. Fontes: suas conversas com o Claude Code e os arquivos de "
          "código da pasta Mello, tudo lido neste PC.")


def email_do_dia(r, guardar_prints=False):
    dia = date.fromisoformat(r["dia"])
    linhas_novas = sum(p["mais"] for p in r["projetos"].values())
    projs = sorted(r["projetos"].items(), key=lambda kv: -(kv[1]["mais"] + kv[1]["menos"]))
    frase = [f"Você fez {plural(r['pedidos'], 'pedido', 'pedidos')} ao Claude em "
             f"{plural(len(r['conversas']), 'conversa', 'conversas')}" + (f", das {r['inicio']} às {r['fim']}" if r["inicio"] else "")]
    if projs:
        frase.append("e mexeu em " + lista_e(f"{n} (+{num(p['mais'])}" + (f" −{num(p['menos'])}" if p["menos"] else "") + " linhas)" for n, p in projs[:4]) +
                     (f" e mais {plural(len(projs) - 4, 'projeto', 'projetos')}" if len(projs) > 4 else ""))
    e = Email(f"Torre · diário de {SEMANA[dia.weekday()].split('-')[0]}, {dia:%d/%m}",
              f"A Torre lhe enviou o resumo do que você fez na {SEMANA[dia.weekday()]}, {dia:%d/%m}. " if dia.weekday() < 5
              else f"A Torre lhe enviou o resumo do que você fez no {SEMANA[dia.weekday()]}, {dia:%d/%m}. ",
              " ".join(frase) + ".")
    e.abertura += " ".join(frase) + "."
    e.numeros([(num(r["pedidos"]), "pedidos"), (num(len(r["conversas"])), "conversas"),
               (num(len(r["projetos"])), "projetos"), (num(linhas_novas), "linhas novas")])
    if r["conversas"]:
        e.secao("Em que você trabalhou")
        for c in r["conversas"]:
            e.conversa(c)
    if r["candidatos"]:
        e.secao("Prints do código")
        for k, c in enumerate(r["candidatos"], 1):
            png = print_de_codigo(c)
            legenda = f"{c['projeto']} · {c['arquivo']} · +{c['mais']}" + (f" −{c['menos']}" if c["menos"] else "")
            e.imagem(png, f"código de {c['arquivo']}", legenda)
            if guardar_prints:
                PRINTS.mkdir(parents=True, exist_ok=True)
                (PRINTS / f"{r['dia']}-{k}.png").write_bytes(png)
    if len(projs) > 1:
        e.secao("Projetos")
        e.tabela(["projeto", "arquivos", "linhas +", "linhas −"],
                 [(n, p["arquivos"], num(p["mais"]), num(p["menos"])) for n, p in projs])
    if r["fonte"] == "conversas" and r["candidatos"]:
        e.paragrafo("O código deste dia veio das edições registradas nas conversas. A partir do próximo dia a Torre "
                    "compara os arquivos de verdade, o que pega também o que você mudar à mão.", pequeno=True)
    return e


def guardar_dia(r):
    """Guarda os números do dia (para o balanço da semana) sem as linhas de código."""
    dados = {k: v for k, v in r.items() if k != "candidatos"}
    dados["prints"] = [{"png": f"{r['dia']}-{k}.png", "arquivo": c["arquivo"], "projeto": c["projeto"],
                        "mais": c["mais"], "menos": c["menos"]} for k, c in enumerate(r["candidatos"], 1)]
    gravar_json(DIAS / f"{r['dia']}.json", dados)


# ------------------------------------------------------------ o balanço da semana
def email_da_semana(inicio):
    dias = [inicio + timedelta(days=k) for k in range(7)]
    resumos, destaques = [], []
    for dia in dias:
        guardado = ler_json(DIAS / f"{dia.isoformat()}.json", None)
        if guardado is not None:
            resumos.append(guardado)
            for p in guardado.get("prints", [])[:2]:
                arq = PRINTS / p["png"]
                if arq.exists():
                    destaques.append((p["mais"], dia, p, lambda arq=arq: arq.read_bytes()))
        else:
            r = resumo_do_dia(dia)
            resumos.append(r)
            for c in r["candidatos"][:2]:
                destaques.append((c["mais"], dia, c, lambda c=c: print_de_codigo(c)))
    pedidos = [r["pedidos"] for r in resumos]
    if not any(pedidos) and not any(r["projetos"] for r in resumos):
        return None
    projetos = defaultdict(lambda: {"mais": 0, "menos": 0, "dias": 0})
    for r in resumos:
        for n, p in r["projetos"].items():
            projetos[n]["mais"] += p["mais"]
            projetos[n]["menos"] += p["menos"]
            projetos[n]["dias"] += 1
    conversas = defaultdict(lambda: {"pedidos": 0, "dias": []})
    for dia, r in zip(dias, resumos):
        for c in r["conversas"]:
            conversas[c["titulo"]]["pedidos"] += c["pedidos"]
            conversas[c["titulo"]]["dias"].append(CURTO[dia.weekday()])
    ativos = sum(1 for p, r in zip(pedidos, resumos) if p or r["projetos"])
    linhas = sum(p["mais"] + p["menos"] for p in projetos.values())
    k_max = max(range(7), key=lambda k: pedidos[k])
    fim = dias[-1]
    e = Email(f"Torre · balanço da semana {inicio:%d/%m} a {fim:%d/%m}",
              f"A Torre lhe enviou o balanço da semana de {inicio:%d/%m} a {fim:%d/%m}. ",
              f"{ativos} dias ativos, {num(sum(pedidos))} pedidos, {len(projetos)} projetos.")
    frase = (f"Você trabalhou em {ativos} dos 7 dias, fez {plural(sum(pedidos), 'pedido', 'pedidos')} ao Claude em "
             f"{plural(len(conversas), 'conversa', 'conversas')} e mexeu em {plural(len(projetos), 'projeto', 'projetos')}")
    if pedidos[k_max]:
        frase += f"; o dia mais puxado foi {SEMANA[k_max]} ({plural(pedidos[k_max], 'pedido', 'pedidos')})"
    e.abertura += frase + "."
    e.numeros([(f"{ativos}/7", "dias ativos"), (num(sum(pedidos)), "pedidos"), (num(len(conversas)), "conversas"),
               (num(linhas), "linhas mudadas")])
    e.secao("A semana em gráficos")
    e.imagem(grafico_colunas("Pedidos ao Claude por dia", f"semana de {inicio:%d/%m} a {fim:%d/%m} · total {num(sum(pedidos))}",
                             [f"{CURTO[d.weekday()]} {d:%d}" for d in dias], pedidos),
             "gráfico de pedidos por dia", largura=400)
    if projetos:
        ordem = sorted(projetos.items(), key=lambda kv: -(kv[1]["mais"] + kv[1]["menos"]))
        nomes = [n for n, _ in ordem[:5]]
        valores = [p["mais"] + p["menos"] for _, p in ordem[:5]]
        if len(ordem) > 5:
            nomes.append(f"outros ({len(ordem) - 5})")
            valores.append(sum(p["mais"] + p["menos"] for _, p in ordem[5:]))
        e.imagem(grafico_barras("Linhas de código mudadas por projeto", "linhas novas + apagadas, na semana", nomes, valores),
                 "gráfico de linhas de código por projeto", largura=400)
    e.secao("Dia a dia")
    e.tabela(["dia", "pedidos", "projetos"],
             [(f"{CURTO[d.weekday()]} {d:%d/%m}", num(r["pedidos"]),
               ", ".join(n for n, _ in sorted(r["projetos"].items(), key=lambda kv: -kv[1]["mais"])[:3]) or "—")
              for d, r in zip(dias, resumos)])
    if projetos:
        e.secao("Projetos da semana")
        e.tabela(["projeto", "dias", "linhas +", "linhas −"],
                 [(n, p["dias"], num(p["mais"]), num(p["menos"])) for n, p in ordem])
    if conversas:
        e.secao("Conversas da semana")
        e.tabela(["conversa", "dias", "pedidos"],
                 [(t if len(t) <= 48 else t[:47] + "…", " ".join(dict.fromkeys(c["dias"])), num(c["pedidos"]))
                  for t, c in sorted(conversas.items(), key=lambda kv: -kv[1]["pedidos"])[:10]])
    if destaques:
        e.secao("Destaques do código")
        vistos = set()
        for mais, dia, c, gerar in sorted(destaques, key=lambda t: -t[0]):
            if c["arquivo"] in vistos:
                continue
            vistos.add(c["arquivo"])
            e.imagem(gerar(), f"código de {c['arquivo']}",
                     f"{CURTO[dia.weekday()]} {dia:%d/%m} · {c['projeto']} · {c['arquivo']} · +{c['mais']}")
            if len(vistos) == 3:
                break
    return e


# ------------------------------------------------------------ envio e o automático
def enviar(e, tentativas=3):
    sys.argv = ["jarvis.py", "--texto"]
    sys.path.insert(0, str(AQUI))
    import jarvis  # usa o mesmo envio do resto da Torre (conta e senha do config.json → envio)
    for k in range(tentativas):
        ok, explicacao = jarvis.mandar_email(e.mensagem(RODAPE))
        log(("✉ " if ok else "✖ ") + explicacao)
        if ok:
            return True
        if "recusou" in explicacao or "falta configurar" in explicacao:
            return False
        time.sleep(30)  # logo depois de acordar o PC a internet às vezes ainda não voltou
    return False


def automatico():
    DIARIO.mkdir(exist_ok=True)
    estado = ler_json(ESTADO, {})
    hoje = date.today()
    ontem = hoje - timedelta(days=1)
    if estado.get("ultimo_dia", "") < ontem.isoformat():
        info = ler_json(FOTO_INFO, None)
        mudancas = None
        if info and datetime.fromisoformat(info["quando"]) <= datetime.combine(ontem, hora_do_dia(10, 0)):
            mudancas = comparar_com_foto()  # foto da noite anterior: compara os arquivos de verdade
        r = resumo_do_dia(ontem, mudancas)
        if r["pedidos"] or r["projetos"]:
            e = email_do_dia(r, guardar_prints=True)
            if not enviar(e):
                log(f"o diário de {ontem:%d/%m} não foi; o agendamento tenta de novo")
                return 1
        else:
            log(f"nada para contar de {ontem:%d/%m}")
        guardar_dia(r)
        estado["ultimo_dia"] = ontem.isoformat()
        gravar_json(ESTADO, estado)
        log(f"foto nova dos arquivos: {tirar_foto()} arquivos")
    semana = hoje - timedelta(days=hoje.weekday() + 7)  # segunda-feira da última semana completa
    if estado.get("ultima_semana", "") < semana.isoformat():
        e = email_da_semana(semana)
        if e is not None and not enviar(e):
            log(f"o balanço da semana de {semana:%d/%m} não foi; o agendamento tenta de novo")
            return 1
        estado["ultima_semana"] = semana.isoformat()
        gravar_json(ESTADO, estado)
    return 0


def main(args):
    if "--foto" in args:
        print(f"foto tirada: {tirar_foto()} arquivos de código")
        if not ESTADO.exists():  # começo: o primeiro diário é o de hoje; o primeiro balanço, o desta semana
            hoje = date.today()
            gravar_json(ESTADO, {"ultimo_dia": (hoje - timedelta(days=1)).isoformat(),
                                 "ultima_semana": (hoje - timedelta(days=hoje.weekday() + 7)).isoformat()})
        return 0
    semana = "--previa-semana" in args
    if semana or "--previa" in args:
        chave = "--previa-semana" if semana else "--previa"
        depois = args[args.index(chave) + 1:]
        dia = date.fromisoformat(depois[0]) if depois and re.fullmatch(r"\d{4}-\d\d-\d\d", depois[0]) else date.today()
        if semana:
            e = email_da_semana(dia - timedelta(days=dia.weekday()))
        else:
            e = email_do_dia(resumo_do_dia(dia))
        if e is None:
            print("nada nessa semana")
            return 0
        saida = Path(args[args.index("--saida") + 1]) if "--saida" in args else DIARIO / f"previa-{'semana' if semana else 'dia'}.html"
        saida.parent.mkdir(parents=True, exist_ok=True)
        saida.write_text(e.previa(RODAPE), encoding="utf-8")
        print(f"prévia salva em {saida} · {len(e.imagens)} imagens · assunto: {e.assunto}")
        if "--enviar" in args:
            e.assunto += " (prévia)"
            return 0 if enviar(e) else 1
        return 0
    return automatico()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
