"""O garimpo: procura canais novos que estão indo bem, mede, separa por nicho e marca os sem rosto.

Fica rodando sozinho (servidor), de PAUSA_MINUTOS em PAUSA_MINUTOS, ou roda uma vez com `python -m radar garimpar`.
Gasta só a fatia da cota de hoje que o ajuste `garimpo_percentual` deixa, e para quando ela acaba: o resto fica para
a extensão. O ajuste `garimpo_ligado` desliga o automático sem desligar o botão "Gastar tudo agora"."""
import json
import re
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

from . import banco, gosto, ia, medir, mercado, metricas, risco, youtube
from .config import COTA_DO_GARIMPO, DADOS, MODELO_TEXTO, MODELO_VISAO, RESERVA_POR_CHAVE

# termos de partida por nicho. Um arquivo dados/termos.json ({"Nicho": ["termo", ...]}) soma ou troca estes.
# Os nichos e as buscas do garimpo (refeito em 2026-10-14, pedido do usuário: "buscas melhores e mais alinhadas, para
# que não gaste tantos créditos em lixo"; e depois: "carros, religioso... além do CPM, assuntos que engajam"). Só nichos
# que dão para fazer sem rosto, em inglês e no YouTube dos EUA, onde o CPM é maior e onde o Alerta procura. Saíram
# desenho animado, contos, boxe, futebol, mitologia e curiosidades (CPM baixo e nenhum canal para o Alerta nos 1.687
# vistos) e os termos em português e espanhol.
#
# NICHOS: nicho -> (CPM mínimo, CPM máximo em US$, engajamento de 1 a 3). O CPM é a faixa das pesquisas públicas de
# 2026 (vidIQ, upGrowth, OutlierKit, StreamerCalculator; estimativas, não dados do YouTube). O engajamento é a retenção
# e o tempo assistido que as mesmas fontes apontam: crimes reais, mistério, história e documentário seguram o
# espectador até o fim (3); finanças paga muito mas segura menos (2). Religião tem CPM baixo (US$ 3 a 8; o Google trata
# religião como categoria sensível para anúncio), mas audiência fiel e enorme: entra pelo engajamento.
NICHOS = {
    "Finanças": (15, 50, 2), "Direito": (10, 35, 2), "Imóveis": (8, 30, 2), "Economia": (10, 30, 2),
    "Negócios": (10, 30, 2), "Tecnologia": (8, 25, 2), "Ciência": (5, 25, 3), "Carros": (4, 25, 2),
    "Saúde": (6, 22, 2), "Bilionários": (7, 16, 2), "Geopolítica": (6, 14, 3), "História": (6, 14, 3),
    "Espaço": (5, 12, 3), "Crimes Reais": (4, 10, 3), "Mistério": (4, 10, 3), "Psicologia": (4, 9, 3),
    "Animais": (5, 9, 3), "Vida Selvagem": (5, 9, 3), "Religião": (3, 8, 3),
}


def rpm(nicho: str) -> dict | None:
    """O RPM do nicho: o CPM da faixa pública menos os 45% que o YouTube fica. Estimativa do nicho, não ganho de vídeo."""
    if nicho not in NICHOS:
        return None
    minimo, maximo, _ = NICHOS[nicho]
    return {"nicho": nicho, "minimo": round(minimo * 0.55, 2), "maximo": round(maximo * 0.55, 2)}


def prioridade(nicho: str) -> float:
    """CPM médio do nicho, com até 50% a mais pelo engajamento: o que paga bem E segura o espectador vem primeiro."""
    if nicho not in NICHOS:
        return 0.0 if mercado.irrelevante(nicho) else 8.0     # nicho novo, fora da lista: entra, depois dos da lista
    minimo, maximo, engaja = NICHOS[nicho]
    return (minimo + maximo) / 2 * (1 + 0.25 * (engaja - 1))


CPM = {n: ("alto" if (a + b) / 2 >= 15 else "medio") for n, (a, b, _) in NICHOS.items()}

TERMOS = {
    "Finanças": ["personal finance explained", "money mistakes to avoid", "how the rich avoid taxes",
                 "retirement planning explained", "credit score explained", "stock market explained"],
    "Direito": ["court cases explained", "lawsuit explained", "scams exposed documentary"],
    "Imóveis": ["real estate explained", "housing crisis explained", "why houses are so expensive"],
    "Economia": ["economy explained", "why everything is getting more expensive", "recession explained"],
    "Negócios": ["business documentary", "how companies make money", "rise and fall of a company",
                 "why this company failed"],
    "Tecnologia": ["artificial intelligence explained", "tech documentary", "how it works engineering"],
    "Ciência": ["science explained", "what if scenarios science", "engineering explained", "how things are made"],
    "Carros": ["car buying mistakes", "why this car failed", "car brands explained", "luxury cars explained"],
    "Saúde": ["what happens to your body if", "medical mysteries explained", "how the human body works"],
    "Bilionários": ["billionaire lifestyle documentary", "how billionaires spend their money", "most expensive things"],
    "Geopolítica": ["geopolitics explained", "why this country is so rich", "countries explained"],
    "História": ["history documentary", "ancient civilizations explained", "history of everyday things"],
    "Espaço": ["space documentary", "black hole explained"],
    "Crimes Reais": ["true crime documentary", "unsolved cases documentary"],
    "Mistério": ["unsolved mysteries", "mysteries explained", "strange disappearances"],
    "Psicologia": ["psychology explained", "dark psychology"],
    "Animais": ["strangest animals", "deadliest animals"],
    "Vida Selvagem": ["wildlife documentary", "predators of africa"],
    "Religião": ["bible stories explained", "bible mysteries explained", "christian documentary", "jesus history"],
}

LINGUA = "en"
PAISES_ACEITOS = mercado.ACEITOS   # canal de fora dos países de língua inglesa nem é medido
LIXO_DEPOIS = 2            # termo que rendeu 0 canais em 2 buscas seguidas fica de lado por LIXO_DIAS
LIXO_DIAS = 30

DIAS_DO_VIDEO = 30         # a busca olha vídeos publicados no último mês
REBUSCAR_DIAS = 3          # o mesmo termo só é buscado de novo depois de 3 dias
REPETIR_HORAS = 12         # com a bolsa seca, o termo volta depois de 12 h (10 min depois o YouTube dá os mesmos canais)
CANAL_ATE_MESES = 18       # canal novo: começou a postar há até 18 meses
MINIMO_POR_VIDEO = 10_000  # views por vídeo (mediana dos longos) para entrar no Radar
NOTA_OUTLIER = 3.0         # vídeo com 3 vezes o normal entra no banco (a tela de Outliers mostra 5x ou mais por padrão)

_RODANDO = threading.Lock()


def termos() -> dict[str, list[str]]:
    lista = {k: list(v) for k, v in TERMOS.items()}
    extra = DADOS / "termos.json"
    if extra.exists():
        try:
            for nicho, ts in json.loads(extra.read_text(encoding="utf-8")).items():
                lista.setdefault(nicho, [])
                lista[nicho] += [t for t in ts if t not in lista[nicho]]
        except ValueError:
            pass
    # os termos que o garimpo aprendeu com os títulos que estouraram
    for a in banco.todos("SELECT termo, nicho FROM termos_auto"):
        lista.setdefault(a["nicho"] or "Outro", [])
        if a["termo"] not in lista[a["nicho"] or "Outro"]:
            lista[a["nicho"] or "Outro"].append(a["termo"])
    return lista


def _rendeu(b: dict) -> float:
    """Canais por busca que o termo já trouxe (o que não rendeu nada vai para o fim)."""
    return (b.get("total") or 0) / max(1, b.get("vezes") or 0)


def fora_do_ingles(termo: str) -> bool:
    """Pedido do usuário em 2026-11-03: "as buscas só devem ser feitas em inglês". Termo curto o gosto.lingua não
    reconhece ("policía captura video" dá "?"): o acento já mostra que não é inglês."""
    return not termo.isascii() or gosto.lingua(termo) in ("pt", "es")


def _proximos_termos() -> list[tuple[str, str]]:
    """Um termo de cada nicho por vez, os de CPM alto primeiro. Dentro do nicho: os nunca buscados, depois os que mais
    renderam. Termo que rendeu 0 canais nas últimas LIXO_DEPOIS buscas fica de lado por LIXO_DIAS (era lixo)."""
    feitos = {b["termo"]: b for b in banco.todos("SELECT * FROM buscas_feitas")}
    agora = datetime.now(timezone.utc)
    limite = (agora - timedelta(days=REBUSCAR_DIAS)).isoformat()
    limite_lixo = (agora - timedelta(days=LIXO_DIAS)).isoformat()

    def livre(t):
        b = feitos.get(t)
        if not b:
            return True
        if (b.get("zeros") or 0) >= LIXO_DEPOIS and b["quando"] >= limite_lixo:
            return False
        return b["quando"] < limite
    por_nicho = []
    nichos = sorted(termos().items(), key=lambda kv: -prioridade(kv[0]) if kv[0] != "Procurados" else -100)
    for nicho, ts in nichos:
        if mercado.irrelevante(nicho):
            continue        # nicho que paga pouco ou de histórias narradas não gasta busca (mercado.IRRELEVANTES)
        # termo aprendido em português ou espanhol não vai para o YouTube dos EUA
        livres = sorted((t for t in ts if livre(t) and not fora_do_ingles(t)), key=lambda t: (t in feitos, -_rendeu(feitos.get(t, {}))))
        por_nicho.append([(nicho, t) for t in livres])
    # cada rodada dá mais buscas a quem paga mais e engaja mais: finanças 3, direito 2, religião 1
    ordem = []
    while any(por_nicho):
        for fila in por_nicho:
            vezes = max(1, round(prioridade(fila[0][0]) / 14)) if fila else 0
            for _ in range(vezes):
                if fila:
                    ordem.append(fila.pop(0))
    if not ordem:
        # a bolsa secou: os 474 termos estão todos na espera dos REBUSCAR_DIAS, e aí o garimpo fazia 0 busca e
        # deixava as 17 mil unidades do dia paradas (2026-11-01). Volta nos que não são lixo, do mais antigo
        # para o mais novo, em vez de não procurar nada.
        velhos = []
        for nicho, ts in nichos:
            if mercado.irrelevante(nicho):
                continue
            for t in ts:
                b = feitos.get(t)
                if b and (b.get("zeros") or 0) >= LIXO_DEPOIS and b["quando"] >= limite_lixo:
                    continue
                if fora_do_ingles(t):
                    continue
                if b and b["quando"] >= (agora - timedelta(hours=REPETIR_HORAS)).isoformat():
                    continue
                velhos.append(((b or {}).get("quando") or "", nicho, t))
        ordem = [(nicho, t) for _, nicho, t in sorted(velhos)]
    # o mesmo termo em dois nichos não gasta duas buscas de 100 unidades
    vistos = set()
    return [(nicho, t) for nicho, t in ordem if not (t in vistos or vistos.add(t))]


def _avaliar(ids: list[str], log, contagem: dict, rapido: bool = False, origem: str = "busca") -> list[str]:
    """Mede os canais novos e põe no Radar os que passam. Devolve os que entraram. origem: por onde chegaram."""
    conhecidos = {c["id"]: c for c in medir._canais_do_banco(ids)}
    # canal já medido nesta semana não é lido de novo
    semana = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    novos = [i for i in ids if i not in conhecidos or conhecidos[i]["medido"] < semana]
    if not novos:
        return []
    # filtro barato primeiro (1 unidade a cada 50): canal criado há pouco e com poucos vídeos
    candidatos = []
    limite = (datetime.now(timezone.utc) - timedelta(days=CANAL_ATE_MESES * 31)).isoformat()
    for c in youtube.canais(novos):
        if (c["criado_em"] or "") >= limite and 3 <= (c["videos_total"] or 0) <= 400 and (c.get("pais") or "") in PAISES_ACEITOS:
            candidatos.append(c["id"])
        else:
            banco.gravar("canais", "id", {"id": c["id"], "titulo": c["titulo"], "medido": banco.agora()})
    entraram = []
    for cid, c in medir.medir_canais(candidatos, forcar=True, origem=origem).items():
        if _passa(cid, c) and _completar(c, rapido=rapido):
            entraram.append(cid)
    contagem["novos"] += len(entraram)
    if entraram:
        log(f"{len(entraram)} canais novos no Radar")
    return entraram


def _passa(cid: str, c: dict) -> bool:
    """O canal medido entra no Radar: novo, com views por vídeo e sem risco de desmonetização."""
    meses = metricas.meses_postando(c["primeiro_video"])
    if (c["base_longos"] or 0) < MINIMO_POR_VIDEO or meses is None or meses > CANAL_ATE_MESES:
        return False
    titulos = _titulos_recentes(cid)
    if not em_ingles(titulos):
        return False
    return not risco.avaliar(titulos)   # reaproveitado, em série... não entra no Radar


def _titulos_recentes(cid: str) -> list[str]:
    return [v["titulo"] for v in banco.todos(
        "SELECT titulo FROM videos WHERE canal_id=? ORDER BY publicado DESC LIMIT 20", cid)]


def em_ingles(titulos: list[str]) -> bool:
    """Canal com os títulos em inglês: só ele entra no Radar.

    Pedido do usuário (2026-11-03 e de novo em 2026-11-11): "a pesquisa é sempre em inglês". As buscas já eram em
    inglês, mas a repescagem, os parecidos e a extensão punham canal em português no Radar (484 de 1.895 fora do
    inglês em 2026-11-11, 229 em português): a extensão aceitava português e espanhol, e a repescagem não olhava a
    língua. Vale a língua, não o país: canal em inglês de fora dos EUA (113 no Radar) fica. Vale o inglês em mais da
    metade dos títulos de língua conhecida; título que o gosto.lingua não reconhece ("?") não conta."""
    linguas = Counter(l for l in (gosto.lingua(t) for t in titulos) if l != "?")
    return not linguas or linguas["en"] * 2 > sum(linguas.values())


def tirar_fora_do_ingles(log=print) -> int:
    """Tira do Radar os canais que não passam no em_ingles (os que entraram antes da regra). O que a pessoa pôs
    à mão (origem manual) fica. Só lê o banco, não gasta cota."""
    fora = [c["id"] for c in banco.todos("SELECT id FROM canais WHERE no_radar=1 AND origem<>'manual'")
            if not em_ingles(_titulos_recentes(c["id"]))]
    for cid in fora:
        banco.executar("UPDATE canais SET no_radar=0 WHERE id=?", cid)
    if fora:
        log(f"{len(fora)} canais fora do inglês saíram do Radar")
    return len(fora)


# ---------------------------------------------------------------- categoria em alta e repescagem (2026-11-07)
# As duas ideias vieram de ver o Dotti Finder: canal achado nos vídeos em alta de cada categoria do YouTube (1
# unidade a cada 50 vídeos, a busca custa 100) e o canal que ficou de fora e voltou a crescer.
CATEGORIAS = {"27": "Educação", "28": "Ciência e tecnologia", "25": "Notícias e política", "24": "Entretenimento",
              "22": "Pessoas e blogs", "15": "Animais", "2": "Carros", "19": "Viagens"}
CATEGORIA_DIAS = 1          # cada categoria, em cada país, uma vez por dia
FRACAO_CATEGORIAS = 0.05
REPESCAR_DIAS = 21          # o canal que ficou de fora é olhado de novo depois de 3 semanas
REPESCAR_LOTE = 20
FRACAO_REPESCAGEM = 0.1


@youtube.por("garimpo")
def varrer_categorias(log, orcamento: int, contagem: dict) -> int:
    """Os canais dos vídeos em alta de cada categoria, nos países de língua inglesa. Devolve quantos entraram."""
    inicio, entraram = youtube.cota_hoje()["usado"], 0
    ontem = (datetime.now(timezone.utc) - timedelta(days=CATEGORIA_DIAS)).isoformat()
    n = 0
    for cat, nome in CATEGORIAS.items():
        for regiao in dict.fromkeys(mercado.regiao(k) for k in range(6)):
            termo = f"categoria:{cat}:{regiao}"
            antes = banco.um("SELECT quando, vezes, total FROM buscas_feitas WHERE termo=?", termo) or {}
            if (antes.get("quando") or "") >= ontem:
                continue
            if youtube.cota_hoje()["usado"] - inicio + 60 > orcamento:
                return entraram
            n += 1
            try:
                ids = list(dict.fromkeys(v["canal_id"] for v in youtube.populares(cat, regiao)))
                novos = _avaliar(ids, log, contagem, rapido=True, origem="categoria")
            except youtube.SemCota:
                raise
            except Exception as erro:   # categoria que o país não tem em alta não para o resto
                log(f"[categoria {nome} {regiao}] falhou: {str(erro)[:120]}")
                novos = []
            banco.executar("INSERT OR REPLACE INTO buscas_feitas (termo, nicho, quando, canais, vezes, total, zeros) "
                           "VALUES (?,?,?,?,?,?,0)", termo, "Categoria", banco.agora(), len(novos),
                           (antes.get("vezes") or 0) + 1, (antes.get("total") or 0) + len(novos))
            entraram += len(novos)
    if n:
        log(f"Categorias em alta: {n} listas olhadas, {entraram} canais entraram")
    return entraram


@youtube.por("garimpo")
def repescagem(log, orcamento: int, contagem: dict) -> int:
    """O canal que já foi medido inteiro e ficou de fora é medido de novo; se agora passa, entra no Radar."""
    agora = datetime.now(timezone.utc)
    velho = (agora - timedelta(days=REPESCAR_DIAS)).isoformat()
    novo_ainda = (agora - timedelta(days=CANAL_ATE_MESES * 31)).isoformat()
    ids = [c["id"] for c in banco.todos(
        "SELECT id FROM canais WHERE no_radar=0 AND base_longos IS NOT NULL AND medido<? AND primeiro_video>=? "
        "AND (repescado='' OR repescado<?) ORDER BY base_longos DESC LIMIT 200", velho, novo_ainda, velho)]
    inicio, entraram = youtube.cota_hoje()["usado"], []
    for i in range(0, len(ids), REPESCAR_LOTE):
        if youtube.cota_hoje()["usado"] - inicio + 3 * REPESCAR_LOTE > orcamento:
            break
        lote = ids[i:i + REPESCAR_LOTE]
        for cid, c in medir.medir_canais(lote, forcar=True).items():
            banco.executar("UPDATE canais SET repescado=? WHERE id=?", banco.agora(), cid)
            if _passa(cid, c) and _completar(c, rapido=True):
                banco.executar("UPDATE canais SET origem='repescagem' WHERE id=?", cid)
                entraram.append(cid)
    contagem["novos"] += len(entraram)
    if ids:
        log(f"Repescagem: {min(len(ids), i + REPESCAR_LOTE) if ids else 0} canais olhados de novo, "
            f"{len(entraram)} voltaram para o Radar")
    return len(entraram)


def _completar(c: dict, rapido: bool = False) -> None:
    """Nicho, sem rosto e outliers de um canal que entrou.

    rapido: a procura que a pessoa espera na tela não pergunta ao Groq (que pode levar um minuto esperando o limite);
    o nicho e o rosto ficam para o próximo garimpo (completar_pendentes)."""
    videos = banco.todos("SELECT id, titulo, views, duracao_s, publicado FROM videos WHERE canal_id=? "
                         "ORDER BY views DESC LIMIT 15", c["id"])
    dados = {"id": c["id"], "no_radar": 1}
    if not rapido and (not c["nicho"] or not c.get("subnicho")) and not ia.esgotado(MODELO_TEXTO):
        existentes = [l["subnicho"] for l in banco.todos(
            "SELECT subnicho, COUNT(*) AS n FROM canais WHERE no_radar=1 AND subnicho<>'' AND id<>? "
            "GROUP BY subnicho ORDER BY n DESC LIMIT 80", c["id"])]
        nicho, subnicho = ia.nicho(c["titulo"], [v["titulo"] for v in videos], existentes)
        if nicho and not c["nicho"]:
            dados["nicho"] = nicho
        if subnicho:
            dados["subnicho"] = subnicho
    if not rapido and c["sem_rosto"] is None and not ia.esgotado(MODELO_VISAO):
        resposta = ia.sem_rosto([f"https://i.ytimg.com/vi/{v['id']}/default.jpg" for v in videos])
        if resposta is not None:
            dados["sem_rosto"] = int(resposta)
    nicho_final, sub_final = dados.get("nicho") or c["nicho"], dados.get("subnicho") or c.get("subnicho")
    if mercado.irrelevante(nicho_final, sub_final):
        dados["no_radar"] = 0       # paga pouco ou é de histórias narradas: medido, mas fora do Radar
    # canal com rosto fica de fora: o Radar é de canal dark (pedido do usuário, 2026-10-25). O rosto não é sabido
    # antes de medir, então o canal é medido e só depois cai fora — a medida não se perde, ele fica no banco.
    # `None` (o Groq não respondeu) continua entrando: não sabido não é o mesmo que tem rosto.
    rosto_final = dados.get("sem_rosto", c["sem_rosto"])
    if rosto_final == 0:
        dados["no_radar"] = 0
    banco.gravar("canais", "id", dados)
    for v in videos:
        normal = c["base_curtos"] if metricas.curto(v["duracao_s"]) else c["base_longos"]
        nota = metricas.nota_outlier(v["views"], normal)
        if nota and nota >= NOTA_OUTLIER:
            banco.executar("INSERT OR REPLACE INTO outliers (video_id, canal_id, nota, achado) VALUES (?,?,?,?)",
                           v["id"], c["id"], nota, banco.agora())
    return dados["no_radar"] == 1


# o cadeado dos pendentes é separado do cadeado do garimpo: desde 2026-11-01 esta fase roda fora dele
_PENDENTES = threading.Lock()


def _sem_groq_hoje() -> bool:
    """O Groq já gastou a cota de tokens do dia nos dois modelos: insistir é só dormir (e ela volta em horas)."""
    return ia.esgotado(MODELO_VISAO) and ia.esgotado(MODELO_TEXTO)


@youtube.por("garimpo")
def completar_pendentes(log=print, quantos: int = 80, minutos: float | None = None) -> int:
    """Canais do Radar sem nicho ou sem a resposta do rosto (o Groq estava fora, por exemplo). Não gasta cota.

    minutos: para depois desse tempo (o Groq de imagem aguenta uma pergunta por minuto). Os pendentes vêm sorteados,
    para um canal que nunca tem resposta não ocupar a vez dos outros todo dia."""
    if not _PENDENTES.acquire(blocking=False):
        return 0            # já tem uma rodada de pendentes em pé: duas só brigariam pelas mesmas chaves
    try:
        if _sem_groq_hoje():
            log("O Groq gastou a cota de tokens do dia: os pendentes ficam para quando ela voltar.")
            return 0
        pendentes = banco.todos("SELECT * FROM canais WHERE no_radar=1 AND (sem_rosto IS NULL OR nicho='' OR "
                                "subnicho='') ORDER BY RANDOM() LIMIT ?", quantos)
        ate = time.monotonic() + minutos * 60 if minutos else None
        feitos = 0
        for c in pendentes:
            if ate and time.monotonic() > ate:
                break
            # o canal só ocupa a vez se o modelo que falta nele ainda tem cota de tokens hoje
            falta_visao = c["sem_rosto"] is None and not ia.esgotado(MODELO_VISAO)
            falta_texto = (not c["nicho"] or not c["subnicho"]) and not ia.esgotado(MODELO_TEXTO)
            if not (falta_visao or falta_texto):
                continue
            _completar(c)
            feitos += 1
        if feitos:
            log(f"{feitos} canais do Radar completados (nicho e rosto)")
        elif pendentes:
            log("Os pendentes ficam para quando a cota de tokens do dia do Groq voltar.")
        return feitos
    finally:
        _PENDENTES.release()


MINUTOS_PENDENTES = 45     # o tempo que o fim do garimpo dá ao Groq para os canais sem nicho ou sem o rosto
REMEDIR_HORAS = 20        # canal do Radar ou salvo é medido de novo uma vez por dia
FRACAO_REMEDIR = 0.35      # até 35% da cota do garimpo vai para medir de novo (em alta, novidades)


@youtube.por("garimpo")
def remedir(log, orcamento: int) -> int:
    """Mede de novo os canais do Radar e os salvos: é o que mostra quem está em alta e os vídeos novos da sua base.
    Cada canal custa umas 3 unidades. Os salvos vão primeiro."""
    limite = (datetime.now(timezone.utc) - timedelta(hours=REMEDIR_HORAS)).isoformat()
    ids = [c["canal_id"] for c in banco.todos(
        "SELECT DISTINCT m.canal_id FROM meus_canais m JOIN canais c ON c.id=m.canal_id WHERE c.medido < ?", limite)]
    ids += [c["canal_id"] for c in banco.todos(
        "SELECT DISTINCT s.canal_id FROM salvos s JOIN canais c ON c.id=s.canal_id WHERE c.medido < ?", limite)
        if c["canal_id"] not in ids]
    ids += [c["id"] for c in banco.todos("SELECT id FROM canais WHERE no_radar=1 AND medido < ? ORDER BY medido",
                                         limite) if c["id"] not in ids]
    inicio, feitos = youtube.cota_hoje()["usado"], 0
    for i in range(0, len(ids), 20):
        if youtube.cota_hoje()["usado"] - inicio + 70 > orcamento:
            break
        lote = ids[i:i + 20]
        for c in medir.medir_canais(lote, forcar=True).values():
            if c["no_radar"]:
                _completar(c, rapido=True)     # o Groq fica com o completar_pendentes, no fim do garimpo
        feitos += len(lote)
    if feitos:
        log(f"{feitos} canais medidos de novo (em alta e novidades)")
    return feitos


FILA_NAVEGADOR = DADOS / "fila-navegador.txt"
FRACAO_FILA = 0.3          # até 30% da cota do garimpo vai para a fila de canais achados no navegador
FILA_LOTE = 40             # canais por lote (o filtro barato dos canais custa 1 unidade a cada 50)


@youtube.por("garimpo")
def fila_do_navegador(log, orcamento: int) -> int:
    """Mede os canais de `dados/fila-navegador.txt` e põe no Radar os que passam.

    A busca da API custa 100 unidades e devolve 20 canais; a mesma busca feita no navegador (o Claude lendo a página
    de resultados do YouTube) não custa nada, e aqui só a medida gasta cota: umas 3 unidades por canal. Então uma
    fila grande de canais achados assim rende muito mais canal por unidade do que buscar. Cada garimpo come um
    pedaço da fila, do começo, e reescreve o arquivo sem os que já olhou."""
    if not FILA_NAVEGADOR.exists():
        return 0
    ids = [l.strip() for l in FILA_NAVEGADOR.read_text(encoding="utf-8").splitlines() if l.strip()]
    if not ids:
        return 0
    contagem = {"novos": 0, "buscas": 0}
    inicio, olhados = youtube.cota_hoje()["usado"], 0
    for i in range(0, len(ids), FILA_LOTE):
        if youtube.cota_hoje()["usado"] - inicio + 3 * FILA_LOTE > orcamento:
            break
        try:
            _avaliar(ids[i:i + FILA_LOTE], log, contagem, rapido=True, origem="navegador")
        except youtube.SemCota:
            break
        except Exception as erro:          # um lote ruim não para o resto da fila
            log(f"fila do navegador: lote {i} falhou: {erro}")
        olhados = i + FILA_LOTE
    if olhados:
        FILA_NAVEGADOR.write_text("\n".join(ids[olhados:]), encoding="utf-8")
        log(f"Fila do navegador: {min(olhados, len(ids))} canais olhados, {contagem['novos']} entraram no Radar, "
            f"{max(0, len(ids) - olhados)} ainda na fila")
    return contagem["novos"]


MAX_TERMOS_AUTO = 400


@youtube.por("garimpo")
def aprender_termos(log, nichos_por_vez: int = 5) -> int:
    """Os títulos que estouraram viram buscas novas: o garimpo vai achando sozinho onde mais procurar."""
    if banco.um("SELECT COUNT(*) AS n FROM termos_auto")["n"] >= MAX_TERMOS_AUTO:
        return 0
    semana = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    nichos = banco.todos(
        "SELECT c.nicho, COUNT(*) AS n FROM outliers o JOIN canais c ON c.id=o.canal_id WHERE o.achado >= ? "
        f"AND c.nicho NOT IN ({','.join('?' * len(mercado.IRRELEVANTES))}) GROUP BY c.nicho ORDER BY n DESC LIMIT ?",
        semana, *mercado.IRRELEVANTES, nichos_por_vez)
    novos = 0
    for n in nichos:
        titulos = [v["titulo"] for v in banco.todos(
            "SELECT v.titulo FROM outliers o JOIN videos v ON v.id=o.video_id JOIN canais c ON c.id=o.canal_id "
            "WHERE c.nicho=? ORDER BY o.achado DESC, o.nota DESC LIMIT 20", n["nicho"])]
        for termo in ia.sugerir_termos(n["nicho"], titulos):
            if not banco.um("SELECT 1 AS x FROM termos_auto WHERE lower(termo)=lower(?)", termo):
                banco.executar("INSERT OR IGNORE INTO termos_auto (termo, nicho, origem, criado) VALUES (?,?,?,?)",
                               termo, n["nicho"], "outliers", banco.agora())
                novos += 1
    if novos:
        log(f"{novos} buscas novas aprendidas com os vídeos que estouraram")
    return novos


# ---------------------------------------------------------------- os ajustes do garimpo (2026-11-01)
# Antes o garimpo rodava uma vez por dia e a fatia da cota era a RADAR_COTA_GARIMPO do .env, que só mudava mexendo
# no arquivo e religando. Pedido do usuário: "coloque uma opção de pode gastar e a opção de quantos por cento", e
# "o radar tem que ficar garimpando". Agora as duas moram na tabela `ajustes` (o mesmo jeito do fila_limite) e
# valem na hora, e o garimpo recomeça sozinho enquanto a fatia do dia não acabar.

PERCENTUAL_PADRAO = max(1, min(100, int(round(COTA_DO_GARIMPO * 100))))
PAUSA_MINUTOS = 10         # descanso entre um garimpo e o próximo, para não emendar um no outro sem respirar
UMA_BUSCA = 110            # custo de uma busca mais a medida do que ela traz: abaixo disso não vale recomeçar


def ligado() -> bool:
    """Se o garimpo automático pode gastar cota. Desligado, só o botão 'Gastar tudo agora' roda."""
    linha = banco.um("SELECT valor FROM ajustes WHERE chave='garimpo_ligado'")
    return linha["valor"] == "1" if linha else True


def definir_ligado(v: bool) -> bool:
    banco.executar("INSERT OR REPLACE INTO ajustes (chave, valor) VALUES ('garimpo_ligado', ?)", "1" if v else "0")
    return bool(v)


def percentual() -> int:
    """Quanto da cota do dia o garimpo pode gastar, de 1 a 100. O resto fica para a extensão e para as telas."""
    linha = banco.um("SELECT valor FROM ajustes WHERE chave='garimpo_percentual'")
    try:
        return max(1, min(100, int(linha["valor"]))) if linha else PERCENTUAL_PADRAO
    except (TypeError, ValueError):
        return PERCENTUAL_PADRAO


def definir_percentual(n: int) -> int:
    n = max(1, min(100, int(n)))
    banco.executar("INSERT OR REPLACE INTO ajustes (chave, valor) VALUES ('garimpo_percentual', ?)", str(n))
    return n


def fatia_do_dia() -> dict:
    """A fatia da cota de hoje que é do garimpo, quanto ele já gastou e quanto ainda pode gastar.

    A conta é sobre o total do dia, não sobre o que está livre agora: assim a porcentagem é mesmo um teto diário e
    sobra cota para a extensão, em vez de o garimpo ir comendo uma fatia do que resta a cada rodada até não sobrar
    nada. O gasto sai do `cota_motivo`, onde o @youtube.por("garimpo") já carimba tudo que o garimpo pede."""
    cota = youtube.cota_hoje()
    reserva = cota["chaves"] * RESERVA_POR_CHAVE      # o que fica para a pessoa pesquisar, nunca do garimpo
    teto = min(int(cota["total"] * percentual() / 100), max(0, cota["total"] - reserva))
    gasto = next((m["unidades"] for m in youtube.gasto_por_motivo() if m["motivo"] == "garimpo"), 0)
    return {"teto": teto, "gasto": gasto, "reserva": reserva,
            "resta": max(0, min(teto - gasto, cota["livre"] - reserva))}


def hora_de_garimpar(ultimo: dict | None) -> bool:
    """O garimpo fica rodando enquanto a fatia do dia aguentar: recomeça PAUSA_MINUTOS depois do anterior e só para
    quando o que resta da fatia não paga nem uma busca (ou quando a pessoa desliga o 'pode gastar')."""
    if _RODANDO.locked() or not ligado():
        return False
    if fatia_do_dia()["resta"] < UMA_BUSCA:
        return False
    if not ultimo:
        return True
    return metricas.dias_desde(ultimo["inicio"]) > PAUSA_MINUTOS / 1440


@youtube.por("garimpo")
def rodar(log=print, unidades: int | None = None) -> dict:
    if not _RODANDO.acquire(blocking=False):
        return {"ok": False, "motivo": "Já tem um garimpo rodando."}
    gid = banco.executar("INSERT INTO garimpos (inicio) VALUES (?)", banco.agora())
    linhas = []

    def anotar(texto):
        linhas.append(f"{datetime.now().strftime('%H:%M:%S')} {texto}")
        banco.executar("UPDATE garimpos SET linhas=? WHERE id=?", json.dumps(linhas[-200:], ensure_ascii=False), gid)
        log(texto)

    contagem = {"novos": 0, "buscas": 0}
    inicio = youtube.cota_hoje()["usado"]
    orcamento = unidades if unidades is not None else fatia_do_dia()["resta"]
    estado = "pronto"
    try:
        anotar(f"Garimpo começou com {orcamento} unidades de cota.")
        tirar_fora_do_ingles(anotar)
        remedir(anotar, int(orcamento * FRACAO_REMEDIR))
        # antes das buscas: a fila do navegador é o canal mais barato por unidade (só a medida custa cota)
        contagem["novos"] += fila_do_navegador(anotar, int(orcamento * FRACAO_FILA))
        # os canais que entram já somam no contador dentro de _avaliar e da repescagem
        varrer_categorias(anotar, int(orcamento * FRACAO_CATEGORIAS), contagem)
        repescagem(anotar, int(orcamento * FRACAO_REPESCAGEM), contagem)
        depois = (datetime.now(timezone.utc) - timedelta(days=DIAS_DO_VIDEO)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for n, (nicho, termo) in enumerate(_proximos_termos()):
            if youtube.cota_hoje()["usado"] - inicio + 110 > orcamento:
                anotar("A parte da cota do garimpo acabou por hoje.")
                break
            # em inglês, nos países de língua inglesa (os EUA em duas de cada três buscas): o CPM é maior lá
            busca = termo if gosto.lingua(termo) not in ("pt", "es") else (ia.traduzir_titulo(termo, ["en"]).get("en") or termo)
            try:
                achados = youtube.buscar(busca, publicado_depois=depois, duracao="medium" if n % 2 else "long",
                                         regiao=mercado.regiao(n), idioma=LINGUA)
                contagem["buscas"] += 1
                ids = list(dict.fromkeys(a["canal_id"] for a in achados))
                # rapido: o nicho e o rosto dos que entraram ficam para o completar_pendentes, no fim
                entraram = _avaliar(ids, anotar, contagem, rapido=True)
            except youtube.SemCota:
                raise
            except Exception as erro:   # um termo ruim não para o garimpo
                anotar(f"[{nicho}] \"{termo}\" falhou: {erro}")
                continue
            # quanto cada termo rende, para o próximo garimpo gastar nos que trazem canal e largar o lixo
            antes = banco.um("SELECT quando, vezes, total, zeros FROM buscas_feitas WHERE termo=?", termo) or {}
            # 0 numa busca repetida antes dos REBUSCAR_DIAS não diz que o termo é lixo: os canais são os mesmos da
            # outra vez, já no Radar (2026-11-03: assim os 406 termos viraram lixo e o garimpo parou de buscar)
            cedo = (antes.get("quando") or "") >= (datetime.now(timezone.utc) - timedelta(days=REBUSCAR_DIAS)).isoformat()
            zeros = 0 if entraram else (antes.get("zeros") or 0) + (0 if cedo else 1)
            banco.executar("INSERT OR REPLACE INTO buscas_feitas (termo, nicho, quando, canais, vezes, total, zeros) "
                           "VALUES (?,?,?,?,?,?,?)", termo, nicho, banco.agora(), len(entraram),
                           (antes.get("vezes") or 0) + 1, (antes.get("total") or 0) + len(entraram),
                           zeros)
            # "Procurados" é a lista das procuras da pessoa, não um nicho: o nicho desses fica com o Groq
            for cid in entraram if nicho != "Procurados" else []:
                banco.executar("UPDATE canais SET nicho=COALESCE(NULLIF(nicho,''), ?) WHERE id=?", nicho, cid)
            anotar(f"[{nicho}] \"{termo}\": {len(ids)} canais vistos, {len(entraram)} entraram")
        achar_parecidos_dos_salvos(anotar, orcamento - (youtube.cota_hoje()["usado"] - inicio), contagem)
        aprender_termos(anotar)
    except youtube.SemCota as erro:
        anotar(str(erro))
    except Exception as erro:  # o garimpo nunca derruba o servidor
        estado = "erro"
        anotar(f"Erro: {erro}")
    finally:
        gasto = youtube.cota_hoje()["usado"] - inicio
        banco.executar("UPDATE garimpos SET fim=?, unidades=?, buscas=?, canais_novos=?, estado=? WHERE id=?",
                       banco.agora(), gasto, contagem["buscas"], contagem["novos"], estado, gid)
        _RODANDO.release()
    # fora do cadeado e por último: o Groq espera o limite do minuto, e a cota já foi gasta nas buscas (2026-10-30, o
    # garimpo ficou 20 horas preso aqui antes da primeira busca). Não gasta cota, então roda mesmo sem cota. Deixar
    # isto dentro do cadeado atrasava a busca do garimpo seguinte em até MINUTOS_PENDENTES (2026-11-01).
    try:
        completar_pendentes(anotar, minutos=MINUTOS_PENDENTES)
    except Exception as erro:
        anotar(f"Erro ao completar os pendentes: {erro}")
    anotar(f"Fim: {contagem['buscas']} buscas, {contagem['novos']} canais novos, {gasto} unidades.")
    return {"ok": True, "id": gid, **contagem, "unidades": gasto}


# ---------------------------------------------------------------- gastar tudo (o botão do menu, antes de desligar o PC)

GASTANDO = {"rodando": False, "inicio": 0, "orcamento": 0}


@youtube.por("garimpo")
def gastar_tudo(log=print) -> None:
    """Usa toda a cota livre de hoje: o garimpo com 100% e, se os termos acabarem antes (cada um só volta depois de
    3 dias), procuras com termos sorteados dos nichos, de jeitos diferentes, até sobrar menos que uma busca."""
    import random
    from . import perfil
    if GASTANDO["rodando"]:
        return
    cota = youtube.cota_hoje()
    GASTANDO.update(rodando=True, inicio=cota["usado"], orcamento=cota["livre"])
    try:
        rodar(log, unidades=cota["livre"])
        lista = [t for ts in termos().values() for t in ts]
        for _ in range(200):
            if youtube.cota_hoje()["livre"] < 260 or not lista:
                break
            try:
                perfil.procurar(random.choice(lista), random.randrange(len(perfil.JEITOS)))
            except youtube.SemCota:
                break
            except Exception as erro:   # um termo ruim não para o resto
                log(f"procura extra falhou: {erro}")
        completar_pendentes(log)
    finally:
        GASTANDO["rodando"] = False


def estado_gasto() -> dict:
    cota = youtube.cota_hoje()
    rodando = GASTANDO["rodando"] or _RODANDO.locked() or _PENDENTES.locked()
    ultimo = banco.um("SELECT inicio FROM garimpos ORDER BY id DESC LIMIT 1")
    return {**cota, "garimpando": rodando, "ultimo_garimpo": ultimo["inicio"] if ultimo else "",
            # os dois ajustes e a fatia do dia, para o quadro dos créditos mostrar e deixar mudar
            "garimpo_ligado": ligado(), "garimpo_percentual": percentual(), "fatia": fatia_do_dia(),
            # em que a cota de hoje foi gasta, para a tela não só dizer quanto sobrou mas onde foi
            "motivos": [{**m, "rotulo": youtube.MOTIVOS.get(m["motivo"], m["motivo"])}
                        for m in youtube.gasto_por_motivo()],
            "gasto": max(0, cota["usado"] - GASTANDO["inicio"]) if GASTANDO["rodando"] else 0,
            "orcamento": GASTANDO["orcamento"] if GASTANDO["rodando"] else 0}


# ---------------------------------------------------------------- canais parecidos

# Os parecidos de antes (chave "parecidos:") eram de qualquer assunto: no Canada Insight (marcas de supermercado), 20
# dos 24 eram audiolivro, cabelo crespo, academia e novela chinesa. A busca era o título inteiro dos 2 vídeos mais
# vistos (os dois traduzidos para o português) e bastava aparecer uma vez. A chave nova descarta essas listas.
CHAVE_PARECIDOS = "parecidos2:"
BUSCAS_PARECIDOS = 4          # 100 unidades cada
CANDIDATOS_MEDIDOS = 40       # medir custa umas 3 unidades por canal
MINIMO_PARECENCA = 0.2        # parte dos títulos do candidato que falam do assunto do canal (0 a 1)
_LINGUAS_DA_BUSCA = ("pt", "es", "en")


def _titulos_longos(canal_id: str, quantos: int) -> list[str]:
    return [v["titulo"] for v in banco.todos(
        "SELECT titulo FROM videos WHERE canal_id=? AND duracao_s>180 ORDER BY views DESC LIMIT ?", canal_id, quantos)]


def _assunto_do_canal(canal_id: str) -> set[str]:
    """As palavras que o canal repete nos títulos (em 2 ou mais vídeos, sem número solto): o assunto dele."""
    contagem = Counter()
    for titulo in _titulos_longos(canal_id, 40):
        contagem.update(p for p in gosto.chaves(titulo) if not p.isdigit())
    return {p for p, n in contagem.items() if n >= 2}


def _palavras_da_busca(titulo: str, assunto: set[str]) -> str:
    """O título virado busca: só as palavras do assunto, na ordem e com os acentos dele, até 6 (o título inteiro, com
    número e parêntese, trazia qualquer coisa)."""
    palavras, vistas = [], set()
    for p in re.findall(r"[^\W\d_]+", titulo):
        chave = gosto._simples(p)
        if chave in assunto and chave not in vistas:
            palavras.append(p)
            vistas.add(chave)
    return " ".join(palavras[:6])


def _busca_do_canal(canal_id: str, assunto: set[str]) -> list[tuple[str, str]]:
    """(busca, língua) dos vídeos que mais renderam, sem repetir o mesmo assunto e no máximo 2 por língua."""
    buscas, por_lingua = [], Counter()
    for titulo in _titulos_longos(canal_id, 15):
        busca = _palavras_da_busca(titulo, assunto)
        chaves = gosto.chaves(busca)
        if len(chaves) < 2:
            continue
        lingua = gosto.lingua(titulo)
        lingua = lingua if lingua in _LINGUAS_DA_BUSCA else ""
        if por_lingua[lingua] >= 2:
            continue
        if any(len(chaves & gosto.chaves(b)) / len(chaves) >= .6 for b, _ in buscas):
            continue
        buscas.append((busca, lingua))
        por_lingua[lingua] += 1
        if len(buscas) >= BUSCAS_PARECIDOS:
            break
    return buscas


def parecenca_do_canal(canal_id: str, assunto: set[str]) -> float:
    """Parte dos vídeos longos do canal (do banco) cujo título tem 2 ou mais palavras do assunto: 0 a 1."""
    titulos = _titulos_longos(canal_id, 30)
    if not titulos or not assunto:
        return 0.0
    return sum(1 for t in titulos if len(gosto.chaves(t) & assunto) >= 2) / len(titulos)


# A página do canal pede os parecidos por três caminhos ao mesmo tempo (Canais Parecidos, Vídeos do Nicho e a nota
# do nicho). Sem isto, os três procuravam e mediam os mesmos 40 canais de uma vez: três vezes a espera e três vezes
# a cota. Com a trava, o primeiro procura e os outros dois esperam e aproveitam o que ele guardou.
_TRAVAS_PARECIDOS: dict[str, threading.Lock] = {}
_TRAVA_DAS_TRAVAS = threading.Lock()


def _trava_dos_parecidos(canal_id: str) -> threading.Lock:
    with _TRAVA_DAS_TRAVAS:
        return _TRAVAS_PARECIDOS.setdefault(canal_id, threading.Lock())


@youtube.por("garimpo")
def parecidos(canal_id: str, guardar_no_radar: bool = True) -> list[dict]:
    """Canais que fazem o mesmo tipo de vídeo, do mais parecido para o menos (até 400 unidades da busca e a medida dos
    candidatos, guardado 7 dias). Só fica quem fala do mesmo assunto nos próprios títulos."""
    with _trava_dos_parecidos(canal_id):
        return _parecidos(canal_id)


def _parecidos(canal_id: str) -> list[dict]:
    cache = banco.um("SELECT dados, criado FROM traducoes WHERE chave=?", f"{CHAVE_PARECIDOS}{canal_id}")
    semana = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    if cache and cache["criado"] >= semana:
        ids = json.loads(cache["dados"])
    else:
        medir.medir_canais([canal_id])
        assunto = _assunto_do_canal(canal_id)
        vistos = Counter()
        for busca, lingua in _busca_do_canal(canal_id, assunto):
            for posicao, a in enumerate(youtube.buscar(busca, ordem="relevance", idioma=lingua)):
                if a["canal_id"] != canal_id:
                    vistos[a["canal_id"]] += 50 - posicao
        candidatos = [c for c, _ in vistos.most_common(CANDIDATOS_MEDIDOS)]
        medir.medir_canais(candidatos, origem="parecidos")
        nota = {c: parecenca_do_canal(c, assunto) for c in candidatos}
        ids = sorted((c for c in candidatos if nota[c] >= MINIMO_PARECENCA),
                     key=lambda c: (-round(nota[c], 1), -vistos[c]))[:25]
        banco.executar("INSERT OR REPLACE INTO traducoes (chave, dados, criado) VALUES (?,?,?)",
                       f"{CHAVE_PARECIDOS}{canal_id}", json.dumps(ids), banco.agora())
    canais = medir.medir_canais(ids)
    saida = []
    for cid in ids:
        if cid in canais:
            saida.append(medir._canal_publico(canais[cid]))
    return saida


def _parecidos_guardados(canal_id: str) -> bool:
    """A lista de parecidos deste canal já foi procurada nos últimos 7 dias (ler de novo não gasta cota)."""
    cache = banco.um("SELECT criado FROM traducoes WHERE chave=?", f"{CHAVE_PARECIDOS}{canal_id}")
    return bool(cache and cache["criado"] >= (datetime.now(timezone.utc) - timedelta(days=7)).isoformat())


@youtube.por("garimpo")
def concorrentes(canal_id: str, medir_agora: bool = False) -> dict:
    """Os concorrentes do nicho (os canais parecidos) e a nota do nicho, de 0 (lotado) a 10 (fácil de entrar).

    A nota soma três coisas que se explicam sozinhas: quantos concorrentes estão crescendo (há procura, até 5 pontos),
    quantos canais novos (até 6 meses) já fazem 10 mil por vídeo (dá para entrar, até 3) e quantos postaram no último
    mês (quanto menos, mais espaço, até 2). Procurar os parecidos gasta cota: sem a lista guardada, só se pedido."""
    if not medir_agora and not _parecidos_guardados(canal_id):
        return {"medido": False}
    canais = medir._canais_do_banco([c["id"] for c in parecidos(canal_id)])
    dias = lambda d: metricas.dias_desde(d or "")   # noqa: E731
    ativos = [c for c in canais if (dias(c["ultimo_video"]) or 1e9) <= 30]
    crescendo = [c for c in canais if c["fase"] in ("crescendo", "nascendo")]
    novos_ok = [c for c in canais if (dias(c["primeiro_video"]) or 1e9) <= 180 and (c["base_longos"] or 0) >= 10_000]
    total = len(canais)
    nota = (5 * (len(crescendo) / total if total else 0) + 3 * min(1, len(novos_ok) / 3)
            + 2 * (1 - min(1, len(ativos) / 20)))
    nota = round(nota, 1)
    rotulo = "fácil de entrar" if nota >= 7 else "dá para entrar com um bom título" if nota >= 4 else "nicho lotado"
    lista = sorted(canais, key=lambda c: -(c["base_longos"] or 0))[:6]
    return {"medido": True, "total": total, "ativos": len(ativos), "crescendo": len(crescendo),
            "novos_que_deram_certo": len(novos_ok), "nota": nota, "rotulo": rotulo,
            "canais": [medir._canal_publico(c) for c in lista]}


@youtube.por("canal")
def ultimos_videos(canal_id: str, quantos: int = 6, dias: int = 365) -> list[dict]:
    """Os vídeos longos que mais renderam no canal no último ano, com a nota (do banco, sem cota): ao lado de cada
    canal parecido. Antes eram os mais novos, e o vídeo de hoje com 2 views tomava o lugar do que estourou."""
    achado = medir._canais_do_banco([canal_id])
    normal = achado[0]["base_longos"] if achado else None
    corte = (datetime.now(timezone.utc) - timedelta(days=dias)).isoformat()
    videos = banco.todos("SELECT id, titulo, views, publicado, duracao_s FROM videos WHERE canal_id=? AND publicado<>'' "
                         "ORDER BY publicado>=? DESC, views DESC LIMIT ?", canal_id, corte, quantos * 3)
    saida = [v for v in videos if not metricas.curto(v["duracao_s"])][:quantos]
    for v in saida:
        v["nota"] = metricas.nota_outlier(v["views"], normal) if normal else None
    return saida


@youtube.por("canal")
def videos_do_nicho(canal_id: str, quantos: int = 24, dias: int = 365) -> list[dict]:
    """A aba Vídeos do Nicho da extensão: os vídeos longos que passaram do normal (2x ou mais) nos canais parecidos,
    do maior estouro para o menor. Os vídeos vêm do banco; só os parecidos podem gastar cota (guardados 7 dias)."""
    ids = [c["id"] for c in parecidos(canal_id)]
    canais = {c["id"]: c for c in medir._canais_do_banco(ids)}
    if not canais:
        return []
    corte = (datetime.now(timezone.utc) - timedelta(days=dias)).isoformat()
    videos = banco.todos(f"SELECT id, titulo, views, publicado, duracao_s, canal_id FROM videos WHERE canal_id IN "
                         f"({','.join('?' * len(canais))}) AND publicado>=?", *canais, corte)
    saida = []
    for v in videos:
        c = canais[v["canal_id"]]
        if metricas.curto(v["duracao_s"]) or not c["base_longos"]:
            continue
        v["nota"] = metricas.nota_outlier(v["views"], c["base_longos"])
        if v["nota"] and v["nota"] >= 2:
            saida.append({**v, "canal": c["titulo"], "foto": c["foto"], "inscritos": c["inscritos"]})
    return sorted(saida, key=lambda v: -v["nota"])[:quantos]


def achar_parecidos_dos_salvos(log, orcamento: int, contagem: dict) -> None:
    """Cada canal salvo procura os parecidos uma vez por semana, e os bons vão para os Achados de quem salvou."""
    semana = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    salvos = banco.todos("SELECT usuario_id, canal_id FROM salvos WHERE procurado < ? ORDER BY procurado LIMIT 50",
                         semana)
    gasto_inicio = youtube.cota_hoje()["usado"]
    for s in salvos:
        if youtube.cota_hoje()["usado"] - gasto_inicio + 220 > orcamento:
            break
        novos = 0
        for c in parecidos(s["canal_id"]):
            if (c["normal_longos"] or 0) >= MINIMO_POR_VIDEO:
                ja = banco.um("SELECT 1 AS x FROM salvos WHERE usuario_id=? AND canal_id=?", s["usuario_id"], c["id"])
                if not ja:
                    banco.executar("INSERT OR IGNORE INTO achados (usuario_id, canal_id, por_causa_de, criado) "
                                   "VALUES (?,?,?,?)", s["usuario_id"], c["id"], s["canal_id"], banco.agora())
                    novos += 1
        banco.executar("UPDATE salvos SET procurado=? WHERE usuario_id=? AND canal_id=?",
                       banco.agora(), s["usuario_id"], s["canal_id"])
        if novos:
            log(f"Um canal salvo achou {novos} parecidos")
