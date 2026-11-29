"""Escolher a voz do canal: o Radar pede para a fábrica criar o canal e lista as vozes por ela (sem rede).

Desde 2026-11-17 as vozes são as do OpenSpeaker (ai33.pro), pela fábrica. O caminho antigo, das vozes grátis
(VoiceStudio e voicebox, provedor local) com o Radar escrevendo o perfil quando a fábrica não tinha a rota, saiu; os
testes dele foram trocados por estes em 2026-11-29."""
import pytest

from radar import fabrica_api

VOZ = {"voice_id": "omnivoice:community_pt_br_lucas", "nome": "Lucas", "idioma": "pt"}


@pytest.fixture
def pedidos(monkeypatch):
    """A fábrica falsa: guarda cada pedido e devolve o que o teste pôs em `resposta`."""
    feitos = []
    resposta = {"id": "canal-canal-do-marcos"}

    def fabrica_falsa(metodo, caminho, corpo=None, **k):
        feitos.append((metodo, caminho, corpo))
        return resposta
    monkeypatch.setattr(fabrica_api, "_pedir", fabrica_falsa)
    return feitos


def test_cria_o_canal_pela_fabrica_com_a_voz_do_openspeaker(pedidos):
    assert fabrica_api.criar_canal("Canal do Márcos", VOZ) == "canal-canal-do-marcos"
    metodo, caminho, corpo = pedidos[0]
    assert (metodo, caminho) == ("POST", "/api/canais")
    assert corpo["nome"] == "Canal do Márcos" and corpo["base"] == "documentario.yaml"
    assert corpo["voz"] == {"provedor": "openspeaker", "voice_id": "omnivoice:community_pt_br_lucas",
                            "nome": "Lucas", "idioma": "pt"}


def test_nome_e_idioma_compridos_sao_cortados(pedidos):
    fabrica_api.criar_canal("Canal Y", {"voice_id": "v1", "nome": "x" * 200, "idioma": "pt-BR-extra"})
    voz = pedidos[0][2]["voz"]
    assert len(voz["nome"]) == 80 and voz["idioma"] == "pt-BR"


@pytest.mark.parametrize("erro", [("Method Not Allowed", 405), ("Erro 500 da fábrica.", 500)])
def test_erro_da_fabrica_continua_aparecendo(monkeypatch, erro):
    # sem a rota (fábrica antiga) ou quebrada: o Radar não escreve mais o perfil por conta própria
    def quebrada(*a, **k):
        raise fabrica_api.SemFabrica(*erro)
    monkeypatch.setattr(fabrica_api, "_pedir", quebrada)
    with pytest.raises(fabrica_api.SemFabrica):
        fabrica_api.criar_canal("Canal X", VOZ)


def test_lista_so_as_vozes_da_lingua(monkeypatch):
    catalogo = [{"voice_id": "a", "idioma": "pt"}, {"voice_id": "b", "idioma": "en"}, {"voice_id": "c", "idioma": ""}]
    caminhos = []

    def com_catalogo(metodo, caminho, *a, **k):
        caminhos.append(caminho)
        return {"vozes": catalogo, "preco_por_mil": 0.5, "tem_mais": 1}
    monkeypatch.setattr(fabrica_api, "_pedir", com_catalogo)
    r = fabrica_api.vozes("português", genero="female")
    caminho = caminhos[0]
    assert caminho.startswith("/api/vozes/openspeaker?") and "idioma=pt" in caminho and "genero=female" in caminho
    # a fábrica antiga não filtra: as vozes de outra língua saem, as sem língua ficam
    assert [v["voice_id"] for v in r["vozes"]] == ["a", "c"]
    assert r["preco_por_mil"] == 0.5 and r["tem_mais"] is True


def test_genero_estranho_nao_vai_para_a_fabrica(pedidos):
    pedidos.clear()
    fabrica_api.vozes("inglês", genero="qualquer")
    caminho = pedidos[0][1]
    assert "idioma=en" in caminho and "genero=&" in caminho
