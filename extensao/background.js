// Faz os pedidos ao servidor do Radar pela página do YouTube: o content script não fala direto com o servidor.
const PADRAO = "http://127.0.0.1:8400";
importScripts("claude-projetos.js", "dia-dados.js");

async function config() {
  const { servidor, token } = await chrome.storage.local.get(["servidor", "token"]);
  return { servidor: (servidor || PADRAO).replace(/\/+$/, ""), token };
}

// Ligar o Radar de novo (ou o Windows acordar) derrubava um pedido e a página ficava sem números até alguém apertar
// F5. Agora o pedido que não chega é tentado mais duas vezes, com uma pausa curta, que é o tempo de o servidor subir.
const TENTATIVAS = 3;
const pausa = (ms) => new Promise((ok) => setTimeout(ok, ms));

async function pedir({ caminho, metodo = "GET", corpo }) {
  const { servidor, token } = await config();
  // sem token vale o acesso livre do Radar neste computador (sem e-mail e senha)
  for (let tentativa = 1; ; tentativa++) {
    try {
      const r = await fetch(servidor + caminho, {
        method: metodo,
        headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
        body: corpo ? JSON.stringify(corpo) : undefined,
      });
      const dados = await r.json().catch(() => ({}));
      if (r.status === 401) await chrome.storage.local.remove("token");
      // 502/503/504 é o Radar reiniciando: vale esperar e pedir de novo, como se não tivesse chegado
      if ([502, 503, 504].includes(r.status) && tentativa < TENTATIVAS) { await pausa(700 * tentativa); continue; }
      return r.ok ? { dados } : { erro: dados.detail || `Erro ${r.status}`, status: r.status };
    } catch (e) {
      if (tentativa < TENTATIVAS) { await pausa(700 * tentativa); continue; }
      return { erro: "O servidor do Radar não respondeu. Ele está ligado?", status: 0 };
    }
  }
}

// o registro da troca de conta do "procurar ideia" (o mesmo diaTrocaLog do content.js)
// em fila (filaTrocaLog): várias abas gravando juntas apagavam as linhas umas das outras
let filaTrocaLog = Promise.resolve();
function registrarTrocaBg(passo, url = "background") {
  const linha = { t: new Date().toISOString(), url, passo };
  // vai também ao Radar (dados/troca-log.txt), para conferir sem abrir o Chrome (2026-11-26)
  pedir({ caminho: "/api/ext/troca-log", metodo: "POST", corpo: linha }).catch(() => {});
  filaTrocaLog = filaTrocaLog.then(async () => {
    const { diaTrocaLog = [] } = await chrome.storage.local.get("diaTrocaLog");
    await chrome.storage.local.set({ diaTrocaLog: [...diaTrocaLog.slice(-59), linha] });
  }).catch(() => {});
}

// O vídeo ainda subindo no Studio (2026-11-27): a troca de conta vale para o Chrome inteiro e derrubava o upload que
// estava andando em outra aba ("Upload interrupted": o 한국의 미래 morreu 34 s depois de publicado, quando o Postar do
// 日本の革新 trocou a conta). publicar.js avisa a cada 3 s enquanto sobe (subindoPorAba, com validade curta); a troca
// espera até nenhuma aba estar subindo, no máximo 90 minutos. Os avisos da aba mantêm o background acordado.
async function marcarSubindo(abaId, { ate = 0, titulo = "" }) {
  if (abaId == null) return;
  const { subindoPorAba = {} } = await chrome.storage.session.get("subindoPorAba");
  if (ate > Date.now()) subindoPorAba[abaId] = { ate, titulo };
  else delete subindoPorAba[abaId];
  await chrome.storage.session.set({ subindoPorAba });
}
chrome.tabs.onRemoved.addListener((abaId) => { marcarSubindo(abaId, {}).catch(() => {}); });

// O envio visto na rede (2026-11-28). O usuário: "quase todo vídeo que eu subo dá problema". Visto no troca-log: o
// "15 Animais Encontrados SOMENTE em Madagascar" foi publicado às 11:59:54Z e às 12:03:57Z a troca para o 日本の革新
// saiu sem esperar nada: o texto de progresso do Studio não foi achado e a reserva (1,5 MB/s) já tinha vencido. O
// upload morreu ("Upload interrupted"). Agora o background olha as requisições para upload.youtube.com, para onde o
// Studio manda o arquivo: enquanto alguma estiver aberta, ou a última tiver acabado há menos de 45 s (entre um pedaço
// e outro), há vídeo subindo, esteja a aba do Studio em foco ou não.
const SUBIDA_NA_REDE = { urls: ["https://upload.youtube.com/*"] };
let redeEmFila = Promise.resolve();
function mexerNaRede(muda) {
  redeEmFila = redeEmFila.then(async () => {
    const { subidaNaRede = { abertas: {}, ultima: 0 } } = await chrome.storage.session.get("subidaNaRede");
    muda(subidaNaRede);
    await chrome.storage.session.set({ subidaNaRede });
  }).catch(() => {});
  return redeEmFila;
}
chrome.webRequest.onBeforeRequest.addListener((d) => {
  if (d.method === "GET" || d.method === "OPTIONS" || d.method === "HEAD") return;
  mexerNaRede((r) => { r.abertas[d.requestId] = { aba: d.tabId, desde: Date.now() }; r.ultima = Date.now(); });
}, SUBIDA_NA_REDE);
const subidaAcabou = (d) => mexerNaRede((r) => { if (r.abertas[d.requestId]) { delete r.abertas[d.requestId]; r.ultima = Date.now(); } });
chrome.webRequest.onCompleted.addListener(subidaAcabou, SUBIDA_NA_REDE);
chrome.webRequest.onErrorOccurred.addListener(subidaAcabou, SUBIDA_NA_REDE);

// as abas que estão mandando arquivo agora (uma requisição aberta há mais de 3 horas é resto de uma que não fechou)
async function subindoNaRede() {
  await redeEmFila;
  const { subidaNaRede = { abertas: {}, ultima: 0 } } = await chrome.storage.session.get("subidaNaRede");
  const agora = Date.now();
  const abertas = Object.values(subidaNaRede.abertas).filter((a) => agora - a.desde < 3 * 3600e3);
  return { abas: [...new Set(abertas.map((a) => a.aba))], recente: agora - (subidaNaRede.ultima || 0) < 45000 };
}

// 2026-11-27 (o usuário: "às vezes não vai, às vezes não sobe a thumbnail, às vezes não muda de perfil"). Visto no
// troca-log: a fila só segurava a espera do upload. Os Postar apertados enquanto um vídeo subia saíam todos juntos
// quando ele acabava (13:48:27, seis abas de uma vez, quatro para o mesmo canal), cada uma trocando a conta do Chrome
// por cima da outra. Agora a fila segura cada troca até a aba dela começar a subir o vídeo (ou acabar a troca, ou a
// aba fechar), e o mesmo pedido apertado de novo não entra outra vez.
let filaDeTrocas = Promise.resolve();
const trocasNaFila = new Map();   // chave do pedido -> a vez dele na fila
async function esperarUploads(alvo) {
  const fim = Date.now() + 90 * 60 * 1000;
  let avisou = false;
  for (;;) {
    const { subindoPorAba = {} } = await chrome.storage.session.get("subindoPorAba");
    const subindo = Object.values(subindoPorAba).filter((s) => s.ate > Date.now());
    const rede = await subindoNaRede();
    if (rede.abas.length || rede.recente) {
      for (const aba of rede.abas) if (!(subindoPorAba[aba] && subindoPorAba[aba].ate > Date.now())) subindo.push({ titulo: "" });
      if (!subindo.length) subindo.push({ titulo: "" });
    }
    if (!subindo.length) { if (avisou) registrarTrocaBg(`o upload terminou: trocando para ${alvo}`); return; }
    if (Date.now() > fim) { registrarTrocaBg(`esperei 90 minutos o upload e vou trocar para ${alvo} assim mesmo`); return; }
    if (!avisou) {
      avisou = true;
      const nomes = subindo.map((s) => s.titulo).filter(Boolean).join(", ") || "um vídeo";
      registrarTrocaBg(`esperando ${nomes} terminar de subir antes de trocar para ${alvo}`);
      notificar(`espera-upload-${Date.now()}`, "Radar: esperando o upload",
        `${nomes} ainda está subindo no Studio. Troco para ${alvo} quando terminar, para não interromper o envio.`);
    }
    await pausa(3000);
  }
}

// segura a fila enquanto a aba aberta troca de conta e, se veio para postar, até o Studio dela começar a subir (o
// Meu dia avisa "subindo" já no download do vídeo do Radar). Teto: 2 minutos sem pedido, 5 com
async function segurarFila(abaId, comPedido) {
  const fim = Date.now() + (comPedido ? 5 : 2) * 60 * 1000;
  let pegou = 0;
  while (Date.now() < fim) {
    await pausa(1500);
    if (!(await chrome.tabs.get(abaId).catch(() => null))) return registrarTrocaBg(`aba ${abaId} fechada: libero a próxima troca`);
    const { subindoPorAba = {}, trocasPorAba = {} } = await chrome.storage.session.get(["subindoPorAba", "trocasPorAba"]);
    if (subindoPorAba[abaId] && subindoPorAba[abaId].ate > Date.now()) return registrarTrocaBg(`aba ${abaId} já está subindo: libero a próxima troca`);
    if (!trocasPorAba[abaId] && !pegou) pegou = Date.now();
    // sem pedido de postar: a troca leva uns 15 s depois que a aba pega o pedido
    if (!comPedido && pegou && Date.now() - pegou > 25000) return;
  }
  registrarTrocaBg(`aba ${abaId}: passou o tempo de espera, libero a próxima troca`);
}

// abre o YouTube ao lado da aba do clique (na mesma janela: sem windowId ia para a última janela em foco, às vezes
// escondida atrás, onde o YouTube não desenha o menu) e guarda pelo id da aba a conta para trocar, para onde ir depois
// e o pedido do Studio (postar um vídeo ou abrir o upload; content.js pede com "troca-pendente", painel-dia.js com
// "pedido-da-aba"). O pedido ia para o storage comum (diaPostar), valia 5 minutos a partir do clique e o clique
// seguinte apagava o anterior: com a espera do upload, o Studio abria e não postava nada
function abrirParaTrocar(de, alvo, depois, pedido = null) {
  const chave = `${alvo}|${depois}|${pedido ? pedido.id || (pedido.abrirUpload ? "upload" : "") : ""}`;
  if (trocasNaFila.has(chave)) {
    registrarTrocaBg(`pedido repetido para ${alvo}: já está na fila, não abro outra aba`);
    return trocasNaFila.get(chave);
  }
  const vez = filaDeTrocas.then(async () => {
    await esperarUploads(alvo);
    // `de` vazio é o postar sozinho (sem aba de origem): abre na janela em foco
    const aba = await chrome.tabs.create({ url: "https://www.youtube.com/", active: true,
      ...(de && de.windowId >= 0 ? { windowId: de.windowId, index: de.index + 1 } : {}) });
    const { trocasPorAba = {}, pedidosPorAba = {} } = await chrome.storage.session.get(["trocasPorAba", "pedidosPorAba"]);
    trocasPorAba[aba.id] = { alvo, depois, quando: Date.now() };
    if (pedido) pedidosPorAba[aba.id] = { ...pedido, quando: Date.now() };
    await chrome.storage.session.set({ trocasPorAba, pedidosPorAba });
    registrarTrocaBg(`aba ${aba.id} aberta para ${alvo}${depois ? ` (depois: ${depois})` : ""}${pedido && pedido.id ? ` para postar ${pedido.id}` : ""}`);
    return aba;
  });
  trocasNaFila.set(chave, vez);
  filaDeTrocas = vez.then((aba) => segurarFila(aba.id, !!pedido)).catch(() => {}).finally(() => trocasNaFila.delete(chave));
  return vez;
}
// quem pediu não espera o upload acabar para ter resposta: a aba abre sozinha quando chegar a vez
const naFilaOuAberta = (vez) => Promise.race([vez.then(() => ({ ok: true })), pausa(3000).then(() => ({ ok: true, naFila: true }))]);
chrome.tabs.onRemoved.addListener(async (abaId) => {
  const { pedidosPorAba = {} } = await chrome.storage.session.get("pedidosPorAba").catch(() => ({}));
  if (pedidosPorAba[abaId]) { delete pedidosPorAba[abaId]; await chrome.storage.session.set({ pedidosPorAba }).catch(() => {}); }
});

chrome.runtime.onMessage.addListener((msg, _remetente, responder) => {
  if (msg && msg.tipo === "api") {
    pedir(msg).then(responder);
    return true; // resposta assíncrona
  }
  if (msg && msg.tipo === "binario") {        // uma imagem do Radar (a thumbnail de referência), em base64
    binario(msg.caminho).then(responder);
    return true;
  }
  if (msg && msg.tipo === "imagem") {         // a capa do YouTube em base64, para o print do cartão (sem sujar o canvas)
    imagem(msg.url).then(responder);
    return true;
  }
  if (msg && msg.tipo === "sincronizar-claude") {   // o botão "Atualizar do claude.ai" do Radar (site.js)
    sincronizarClaude().then(responder);
    return true;
  }
  if (msg && msg.tipo === "radar") {          // abre uma página do Radar (ex.: o Roteiro com o vídeo de referência)
    config().then(({ servidor }) => chrome.tabs.create({ url: servidor + msg.caminho }));
  }
  if (msg && msg.tipo === "abrir") {
    chrome.tabs.create({ url: msg.url });
  }
  if (msg && msg.tipo === "abrir-dia") abrirDia();       // o "Abrir em aba" do painel do YouTube e o ícone (popup)
  if (msg && msg.tipo === "dia-postado") {               // publicou no Studio: fica verde no Meu dia (publicar.js)
    diaMarcarPostado(msg).then(async (id) => {
      // o vídeo do Canal de teste: o Radar fica sabendo e procura o link dele no canal
      const v = id ? await diaAcharVideo(id) : null;
      if (v && v.testeId) await pedir({ caminho: "/api/ext/teste/postado", metodo: "POST", corpo: { id: v.testeId, titulo: msg.titulo || v.titulo } });
      // o postar sozinho acabou bem: libera o próximo
      const { autoPostando } = await chrome.storage.local.get("autoPostando");
      if (autoPostando && (autoPostando.id === id || autoPostando.id === msg.id)) await chrome.storage.local.remove("autoPostando");
      registrarTrocaBg(`postado no Studio: "${msg.titulo}" → ${id || "não achei no Meu dia"}`); responder({ ok: true, id }); },
      (e) => responder({ erro: String(e) }));
    return true;
  }
  // o "procurar ideia" do Meu dia (2026-11-15, terceira volta do bug): o pedido de troca de conta ia para o storage e a
  // primeira aba do YouTube que carregasse levava, que nem sempre era a aba aberta pelo botão. Agora o background abre
  // a aba e guarda o pedido pelo id dela: só ela pega (content.js pede com "troca-pendente")
  // o Postar do Meu dia (2026-11-16): abria o Studio na conta que estivesse aberta. Agora é o caminho do procurar
  // ideia com a conta do próprio canal e, depois da troca, o Studio dele; o pedido de postar ou de só abrir o upload
  // espera lá, guardado pela aba (pedidosPorAba)
  // o "Avaliar métricas hoje" da aba Canais de teste (canais-teste.js, 2026-11-25): troca para a conta do canal e
  // abre as métricas dele no Studio
  if (msg && msg.tipo === "abrir-canal-studio") {
    const id = /^UC[\w-]{22}$/.test(msg.canalId || "") ? msg.canalId : "";
    const studio = id ? `https://studio.youtube.com/channel/${id}${msg.onde === "analytics" ? "/analytics/tab-overview/period-default" : ""}` : "https://studio.youtube.com/";
    naFilaOuAberta(abrirParaTrocar(_remetente.tab, msg.canalNome, studio)).then(responder, (e) => responder({ erro: String(e) }));
    return true;
  }
  // o Postar da aba Canais de teste (2026-11-25): acha o vídeo guardado pelo id do teste (puxa do Radar se ainda não
  // chegou) e segue o Postar do Meu dia, com a troca para a conta do canal
  // ligou ou desligou o "Postar sozinho" na aba: os vídeos guardados pegam o modo novo já
  if (msg && msg.tipo === "teste-sincronizar") {
    olharTestes().then(() => responder({ ok: true }), (e) => responder({ erro: String(e) }));
    return true;
  }
  if (msg && msg.tipo === "teste-postar") {
    (async () => {
      const achar = async () => {
        const { [DIA_AMANHA]: fila = [] } = await chrome.storage.local.get(DIA_AMANHA);
        return (await lerDia()).videos.find((v) => v.testeId === msg.testeId) || fila.find((v) => v.testeId === msg.testeId);
      };
      let v = await achar();
      if (!v) { await olharTestes().catch(() => {}); v = await achar(); }
      if (!v) throw new Error("o vídeo ainda não chegou na extensão: tente de novo em um minuto");
      const studio = /^UC[\w-]{22}$/.test(v.canal || "") ? `https://studio.youtube.com/channel/${v.canal}` : "https://studio.youtube.com/";
      return naFilaOuAberta(abrirParaTrocar(_remetente.tab, v.canalNome, studio, { id: v.id, canal: v.canal || "" }));
    })().then(responder, (e) => responder({ erro: String(e.message || e) }));
    return true;
  }
  if (msg && msg.tipo === "postar-no-canal") {
    // vai para a raiz do Studio, que abre o canal da conta da aba: o endereço /channel/<id> direto, logo depois da
    // troca, deu "Oops" no teste com João o Lobo (2026-11-16). O painel do Studio confere o canal antes de subir
    const pedido = msg.id ? { id: msg.id, canal: msg.canalId || "" } : msg.soAbrir ? null : { abrirUpload: true, canal: msg.canalId || "" };
    // 2026-11-25: a raiz do Studio não segue a conta do YouTube, volta para o último canal aberto no Studio (o Postar
    // do 한국의 미래 caía no Australia Insight e parava em "este Studio é de outro canal"). Visto no Chrome: depois da
    // troca, o /channel/<id> direto abre o canal certo
    const studio = /^UC[\w-]{22}$/.test(msg.canalId || "") ? `https://studio.youtube.com/channel/${msg.canalId}` : "https://studio.youtube.com/";
    naFilaOuAberta(abrirParaTrocar(_remetente.tab, msg.canalNome, studio, pedido)).then(responder, (e) => responder({ erro: String(e) }));
    return true;
  }
  if (msg && msg.tipo === "procurar-ideia") {
    naFilaOuAberta(abrirParaTrocar(_remetente.tab, msg.alvo, "")).then(responder, (e) => responder({ erro: String(e) }));
    return true;
  }
  if (msg && msg.tipo === "canva-canal") {             // a caixinha do Canva: o canal escolhido para o PNG baixado
    mandarDoCanva(_remetente.tab && _remetente.tab.id, msg.canal).then(responder, (e) => responder({ erro: String(e) }));
    return true;
  }
  if (msg && msg.tipo === "subindo") {                  // o vídeo ainda subindo no Studio (publicar.js)
    marcarSubindo(_remetente.tab && _remetente.tab.id, msg).then(() => responder({ ok: true }), () => responder({ ok: false }));
    return true;
  }
  if (msg && msg.tipo === "troca-log") { registrarTrocaBg(msg.passo, `aba ${_remetente.tab ? _remetente.tab.id : "?"} ${msg.url || ""}`); return; }
  // o pedido do Studio guardado pela aba (painel-dia.js): olha sem apagar (a aba ainda pode ir ao Studio do canal
  // certo e voltar aqui) e apaga com `pegar`. Vale 10 minutos a partir de a aba abrir
  if (msg && msg.tipo === "pedido-da-aba") {
    const id = _remetente.tab && _remetente.tab.id;
    chrome.storage.session.get("pedidosPorAba").then(async ({ pedidosPorAba = {} }) => {
      const p = pedidosPorAba[id];
      if (p && msg.pegar) { delete pedidosPorAba[id]; await chrome.storage.session.set({ pedidosPorAba }); }
      responder(p && Date.now() - p.quando < 10 * 60 * 1000 ? p : {});
    });
    return true;
  }
  if (msg && msg.tipo === "troca-pendente") {
    const id = _remetente.tab && _remetente.tab.id;
    chrome.storage.session.get("trocasPorAba").then(async ({ trocasPorAba = {} }) => {
      const p = trocasPorAba[id];
      if (p) { delete trocasPorAba[id]; await chrome.storage.session.set({ trocasPorAba }); }
      if (p) registrarTrocaBg(`aba ${id} pegou o pedido ${p.alvo}`);
      responder(p && Date.now() - p.quando < 2 * 60 * 1000 ? { alvo: p.alvo, depois: p.depois || "" } : {});
    });
    return true;
  }
  if (msg && msg.tipo === "radar-endereco") {            // o Meu dia baixa o vídeo da fábrica direto do Radar (dia.js)
    config().then(responder);
    return true;
  }
  if (msg && msg.tipo === "dia-video") {                 // um pedido da Nova produção entra no Meu dia (content.js)
    diaNovoVideo(msg.video).then(() => responder({ ok: true }), (e) => responder({ erro: String(e) }));
    return true;
  }
});

async function imagem(url) {
  if (!/^https:\/\/i\.ytimg\.com\//.test(url || "")) return { erro: "endereço de imagem não aceito" };
  try {
    const r = await fetch(url);
    if (!r.ok) return { erro: `Erro ${r.status}` };
    const bytes = new Uint8Array(await r.arrayBuffer());
    let texto = "";
    for (let i = 0; i < bytes.length; i += 0x8000) texto += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    return { base64: btoa(texto), tipo: r.headers.get("content-type") || "image/jpeg" };
  } catch (e) {
    return { erro: "Não consegui baixar a capa." };
  }
}

async function binario(caminho) {
  const { servidor, token } = await config();
  try {
    const r = await fetch(servidor + caminho, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!r.ok) return { erro: `Erro ${r.status}` };
    const bytes = new Uint8Array(await r.arrayBuffer());
    let texto = "";
    for (let i = 0; i < bytes.length; i += 0x8000) texto += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    return { base64: btoa(texto), tipo: r.headers.get("content-type") || "image/jpeg" };
  } catch (e) {
    return { erro: "O servidor do Radar não respondeu." };
  }
}

// Alt+S (chrome://extensions/shortcuts): o content.js da aba aberta salva o canal do vídeo ou da página do canal;
// Alt+C: o painel-dia.js abre ou fecha o Meu dia na beirada do YouTube
chrome.commands.onCommand.addListener(async (comando) => {
  const tipo = { "salvar-canal": "salvar-canal", "abrir-claude": "painel-dia" }[comando];
  if (!tipo) return;
  const [aba] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (aba && /^https:\/\/(www|studio)\.youtube\.com\//.test(aba.url || "")) chrome.tabs.sendMessage(aba.id, { tipo }).catch(() => {});
});

// Os projetos do claude.ai viram os agentes do Radar (claude-projetos.js): ao abrir o Chrome e a cada meia hora.
// Falhar aqui não tem problema: abrir o claude.ai faz a mesma leitura pela própria página (claude-sync.js)
async function sincronizarClaude() {
  try {
    const r = await sincronizarProjetosClaude("https://claude.ai", (caminho, corpo) => pedir({ caminho, metodo: "POST", corpo }));
    if (!r.erro) await chrome.storage.local.set({ claudeSincronizado: Date.now(), claudeResultado: r.dados });
    return r;
  } catch (e) {
    return { erro: String(e.message || e) + " Abra o claude.ai neste Chrome e tente de novo.", status: 0 };
  }
}
chrome.runtime.onStartup.addListener(() => sincronizarClaude());
// as thumbnails que já estavam no Meu dia vão para Downloads/Radar thumbnails (dia-dados.js), uma vez
chrome.runtime.onInstalled.addListener(() => { diaThumbsParaPasta().catch(() => {}); });
chrome.runtime.onInstalled.addListener(() => {
  chrome.alarms.create("claude-projetos", { periodInMinutes: 30 });
  sincronizarClaude();
});
chrome.alarms.onAlarm.addListener((a) => { if (a.name === "claude-projetos") sincronizarClaude(); });

// o que precisa de você vira notificação do Chrome (radar/avisos.py). O mesmo aviso só volta depois de 12 horas. Radar fora do
// ar também avisa, mas só na segunda volta seguida: ligar o Radar de novo leva um minuto
const AVISAR_DE_NOVO = 12 * 3600 * 1000;

function notificar(chave, titulo, texto, link = "") {
  chrome.notifications.create(`radar:${chave}:${link}`, { type: "basic", iconUrl: "icones/128.png", title: titulo, message: texto || "" });
}

async function olharAvisos() {
  const guardado = await chrome.storage.local.get(["funcoesDesligadas", "avisosVistos", "radarFora"]);
  if ((guardado.funcoesDesligadas || []).includes("avisos")) return;
  const r = await pedir({ caminho: "/api/ext/avisos" });
  const fora = r.erro && !r.status ? (guardado.radarFora || 0) + 1 : 0;
  await chrome.storage.local.set({ radarFora: fora });
  if (fora === 2) notificar("radar-fora", "O Radar está fora do ar", "A fila e os avisos ficam parados até ligar de novo.");
  if (r.erro) return;
  const vistos = guardado.avisosVistos || {}, agora = Date.now(), atuais = {};
  for (const a of r.dados.avisos || []) {
    atuais[a.chave] = vistos[a.chave] || 0;
    if (agora - atuais[a.chave] > AVISAR_DE_NOVO) { notificar(a.chave, a.titulo, a.texto, a.link); atuais[a.chave] = agora; }
  }
  await chrome.storage.local.set({ avisosVistos: atuais });
}

chrome.runtime.onInstalled.addListener(() => chrome.alarms.create("avisos", { periodInMinutes: 5 }));
chrome.runtime.onStartup.addListener(() => chrome.alarms.create("avisos", { periodInMinutes: 5 }));
chrome.alarms.onAlarm.addListener((a) => { if (a.name === "avisos") olharAvisos(); });
chrome.notifications.onClicked.addListener(async (id) => {
  if (id.startsWith("radar:dia-")) { chrome.notifications.clear(id); return abrirDia(); }
  const { servidor } = await config();
  chrome.tabs.create({ url: `${servidor}/${id.split(":").slice(2).join(":")}` });
  chrome.notifications.clear(id);
});

// A % do vídeo em produção no ícone da extensão, no canto do Chrome (pedido do usuário em 2026-11-09). Com mais de um,
// o ícone mostra o mais atrasado e a dica (passar o mouse) lista todos. Nada produzindo: o ícone fica limpo.
async function olharProgresso() {
  const r = await pedir({ caminho: "/api/ext/progresso" });
  const videos = (r.dados && r.dados.videos) || [];
  await chrome.storage.local.set({ progresso: videos });
  if (!videos.length) {
    await chrome.action.setBadgeText({ text: "" });
    await chrome.action.setTitle({ title: "Radar de Canais" });
    return;
  }
  const parado = videos.find((v) => v.estado === "precisa_voce");
  const menor = videos.reduce((a, v) => (v.pct < a.pct ? v : a), videos[0]);
  await chrome.action.setBadgeBackgroundColor({ color: parado ? "#f5b301" : "#ff0000" });
  await chrome.action.setBadgeText({ text: parado ? "!" : `${menor.pct}%` });
  await chrome.action.setTitle({ title: videos.map((v) => `${v.estado === "precisa_voce" ? "parou" : `${v.pct}%`} · ${v.titulo}`).join("\n") });
}
chrome.runtime.onInstalled.addListener(() => { chrome.alarms.create("progresso", { periodInMinutes: 1 }); olharProgresso(); });
chrome.runtime.onStartup.addListener(() => { chrome.alarms.create("progresso", { periodInMinutes: 1 }); olharProgresso(); });
chrome.alarms.onAlarm.addListener((a) => { if (a.name === "progresso") { olharProgresso().catch(() => {}); olharTestes().catch(() => {}).then(() => olharPostarSozinho()).catch(() => {}); } });

// o Canal de teste do Radar (pedido do usuário em 2026-11-25): os vídeos dele entram no Meu dia com o postar sozinho,
// e o Studio sobe cada um com o título, a descrição e as tags do kit do Radar
async function olharTestes() {
  const r = await pedir({ caminho: "/api/ext/teste/pendentes" });
  // a lista vazia também vai: é ela que tira do Meu dia o vídeo de teste que o Radar trocou
  if (r.dados && Array.isArray(r.dados.videos)) await diaTesteSincronizar(r.dados.videos);
}

// ------------------------------------------------------------ postar sozinho (pedido do usuário em 2026-11-24)
// "Uma opção no Meu dia: quando tudo estiver pronto e só faltar o vídeo, o Radar posta quando o vídeo ficar pronto".
// O vídeo marcado (v.auto), com thumbnail e agendamento no futuro, é conferido a cada minuto na fábrica; pronto, abre
// o Studio do canal (o mesmo caminho do Postar) com o pedido `auto`, e o publicar.js faz as etapas e agenda. Um de
// cada vez: `autoPostando` segura os outros até o atual acabar (ou 25 minutos, se a aba morrer no meio).
const AUTO_SEGURA = 25 * 60 * 1000;
const agendaValida = (v) => /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(v.agendar || "") && new Date(v.agendar).getTime() > Date.now() + 5 * 60 * 1000;

// 2026-11-25 (pedido do usuário: "ele só vai me auxiliar a postar ... só posta se eu não postar agendado até a hora"):
// pronto o vídeo, o Radar abre o Studio no modo "ajudar" (sobe, preenche as etapas e põe a data e a hora, mas quem
// aperta Agendar é a pessoa), uma vez por vídeo (`ajudado`). O postar sozinho de verdade (v.auto) só entra
// AUTO_NA_HORA antes da hora marcada, se o vídeo ainda não estiver postado.
const AUTO_NA_HORA = 15 * 60 * 1000;
// 2026-11-28 (pedido do usuário: "retire a postagem automática de tudo, até da extensão; só o auxílio vamos manter"):
// a extensão nunca mais aperta Publicar nem Agendar sozinha. Fica só o "ajudar": abre o Studio, preenche e para.
const POSTAR_SOZINHO = false;
async function olharPostarSozinho() {
  await diaAplicarPadroes().catch(() => 0);   // os vídeos novos ganham a hora e o postar sozinho do padrão do canal
  const { autoPostando, [DIA_AMANHA]: fila = [] } = await chrome.storage.local.get(["autoPostando", DIA_AMANHA]);
  if (autoPostando && Date.now() - autoPostando.quando < AUTO_SEGURA) return;
  const hoje = await lerDia();
  // o vídeo do Canal de teste não tem thumbnail de propósito (semCapa)
  // o Canal de teste com o "Postar sozinho" ligado (2026-11-25): não agenda, publica quando chega a hora do teste
  const deTesteNaHora = (v) => v.teste && v.naHora && v.auto && !v.autoFalhou && v.testeQuando
    && new Date(v.testeQuando).getTime() <= Date.now();
  const candidatos = [...hoje.videos, ...fila].filter((v) => !v.postado && (v.thumb || v.semCapa) && v.canal && v.canalNome
    && (agendaValida(v) || deTesteNaHora(v)));
  for (const v of candidatos) {
    // o do Canal de teste posta sozinho assim que fica pronto, sem esperar a hora nem a pessoa (2026-11-25)
    const naHora = POSTAR_SOZINHO && (deTesteNaHora(v) || (v.auto && !v.autoFalhou && !v.naHora
      && (v.teste || new Date(v.agendar).getTime() - Date.now() <= AUTO_NA_HORA)));
    const ajudar = !naHora && !v.teste && (v.ajudar || v.auto) && !v.ajudado;
    if (!naHora && !ajudar) continue;
    const r = await pedir({ caminho: `/api/ext/postar?titulo=${encodeURIComponent(v.titulo || "")}${v.projeto ? `&nome=${encodeURIComponent(v.projeto)}` : ""}` });
    if (!(r.dados && r.dados.pronto)) continue;
    const modo = naHora ? true : "ajudar";
    if (ajudar) await diaMudarVideo(v.id, (x) => { x.ajudado = Date.now(); });
    await chrome.storage.local.set({ autoPostando: { id: v.id, titulo: v.titulo, quando: Date.now(), modo } });
    const studio = /^UC[\w-]{22}$/.test(v.canal) ? `https://studio.youtube.com/channel/${v.canal}` : "https://studio.youtube.com/";
    if (naHora) {
      registrarTrocaBg(`postar sozinho: "${v.titulo}" não foi postado até perto da hora, abrindo o Studio de ${v.canalNome}`);
      notificar(`dia-auto-${v.id}`, "Radar: postando sozinho", v.naHora
        ? `Chegou a hora de "${v.titulo}". Abrindo o Studio de ${v.canalNome} para publicar.`
        : `"${v.titulo}" não foi postado e a hora está chegando. Abrindo o Studio de ${v.canalNome} para agendar.`);
    } else {
      registrarTrocaBg(`ajudar a postar: "${v.titulo}" pronto na fábrica, abrindo o Studio de ${v.canalNome}`);
      notificar(`dia-ajuda-${v.id}`, "Radar: vídeo pronto para postar", `"${v.titulo}" ficou pronto. Abrindo o Studio de ${v.canalNome}: confira e aperte Agendar.`);
    }
    abrirParaTrocar(null, v.canalNome, studio, { id: v.id, canal: v.canal, auto: modo }).catch(() => {});
    return;
  }
}

/** O Studio contou como acabou o postar sozinho (publicar.js e painel-dia.js). */
async function fimDoAuto({ id, ok, motivo = "" }) {
  const { autoPostando } = await chrome.storage.local.get("autoPostando");
  await chrome.storage.local.remove("autoPostando");
  if (!id) return;
  // o modo ajudar não marca o vídeo como parado: o postar sozinho perto da hora continua valendo
  if (autoPostando && autoPostando.id === id && autoPostando.modo === "ajudar") {
    if (!ok) notificar(`dia-ajuda-parou-${id}`, "Radar: parei de preencher", `${motivo || "Parou no Studio"}. Termine você no Studio.`);
    return;
  }
  if (ok) {
    // agendado, mas alguma etapa reclamou no caminho (ex.: os anúncios não couberam): avisa para conferir
    if (motivo) notificar(`dia-auto-aviso-${id}`, "Radar: agendado, confira", motivo.slice(0, 250));
    return;
  }
  await diaMudarVideo(id, (v) => { v.autoFalhou = motivo || "parou no Studio"; });
  // o vídeo do Canal de teste: a aba dele fica vermelha no Radar e na beirada do YouTube
  const v = await diaAcharVideo(id);
  if (v && v.testeId) await pedir({ caminho: "/api/ext/teste/falhou", metodo: "POST", corpo: { id: v.testeId, motivo: motivo || "o Studio parou no meio" } });
  notificar(`dia-auto-falhou-${id}`, "Radar: não postei sozinho", `${motivo || "Parou no Studio"}. O vídeo não foi agendado: confira no Meu dia.`);
}
chrome.runtime.onMessage.addListener((msg, _remetente, responder) => {
  if (msg && msg.tipo === "auto-fim") { fimDoAuto(msg).then(() => responder({ ok: true }), (e) => responder({ erro: String(e) })); return true; }
});

// ------------------------------------------------------------ Meu dia (dia.html, dia-dados.js)
// A aba abre uma vez só: chamar de novo traz para a frente a que já está aberta
async function abrirDia() {
  const url = chrome.runtime.getURL("dia.html");
  try {
    const [aberta] = await chrome.runtime.getContexts({ contextTypes: ["TAB"], documentUrls: [url] });
    if (aberta && aberta.tabId >= 0) {
      const aba = await chrome.tabs.update(aberta.tabId, { active: true });
      if (aba) await chrome.windows.update(aba.windowId, { focused: true });
      return;
    }
  } catch (e) { /* Chrome antigo sem getContexts: abre outra */ }
  chrome.tabs.create({ url });
}

// O menu do botão direito numa imagem, em qualquer site (Canva, Drive, uma aba com a imagem aberta): "Salvar no Meu
// dia" e, dentro, os canais (pedido do usuário em 2026-11-14: "a opção salvar no Meu dia e a opção do canal, e aí fica
// como feito"). Escolher o canal marca a thumbnail dele como feita. Refeito quando o dia ou a lista de canais muda.
const MENU_THUMB = "dia-thumb";
async function canaisDoDia() {
  const { diaCanais } = await chrome.storage.local.get("diaCanais");
  if (diaCanais && diaCanais.length) return diaCanais;
  const r = await pedir({ caminho: "/api/meus-canais" });
  if (r.erro) return [];
  const canais = (r.dados.canais || []).map((c) => ({ id: c.id, titulo: c.titulo }));
  await chrome.storage.local.set({ diaCanais: canais });
  return canais;
}
async function montarMenuDoDia() {
  const [dia, canais] = await Promise.all([lerDia(), canaisDoDia()]);
  await chrome.contextMenus.removeAll();
  chrome.contextMenus.create({ id: MENU_THUMB, title: "Salvar no Meu dia", contexts: ["image"] });
  for (const c of canais) {
    const feita = dia.thumbs.some((t) => t.canal === c.id) || dia.videos.some((v) => v.canal === c.id && v.thumb);
    const falta = dia.videos.some((v) => v.canal === c.id && !v.thumb);
    chrome.contextMenus.create({ id: `${MENU_THUMB}:c:${c.id}`, parentId: MENU_THUMB, contexts: ["image"],
      title: `${c.titulo}${falta ? "  (falta a thumbnail)" : feita ? "  (já tem thumbnail)" : ""}` });
  }
  chrome.contextMenus.create({ id: `${MENU_THUMB}:sep`, parentId: MENU_THUMB, contexts: ["image"], type: "separator" });
  chrome.contextMenus.create({ id: `${MENU_THUMB}:`, parentId: MENU_THUMB, contexts: ["image"], title: "Sem canal (escolho depois)" });
  chrome.contextMenus.create({ id: "dia-abrir", title: "Abrir o Meu dia", contexts: ["page", "image"] });
}
let menuEsperando = null;
const refazerMenu = () => { clearTimeout(menuEsperando); menuEsperando = setTimeout(() => montarMenuDoDia().catch(() => {}), 200); };
chrome.runtime.onInstalled.addListener(refazerMenu);
chrome.runtime.onStartup.addListener(refazerMenu);
chrome.storage.onChanged.addListener((mudou, area) => { if (area === "local" && (mudou[DIA_CHAVE] || mudou.diaCanais)) refazerMenu(); });

const paraDataUrl = (bytes, tipo) => {
  let texto = "";
  for (let i = 0; i < bytes.length; i += 0x8000) texto += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return `data:${tipo || "image/png"};base64,${btoa(texto)}`;
};

// A imagem do clique: primeiro pela própria página (serve para blob:, para o mesmo site e para quem libera), depois
// pela extensão. Sem nenhum dos dois, a pessoa arrasta a imagem para o Meu dia
async function baixarImagemDoMenu(info, tab) {
  const url = info.srcUrl || "";
  if (url.startsWith("data:image/")) return url;
  if (tab && tab.id >= 0) {
    try {
      const [r] = await chrome.scripting.executeScript({
        target: { tabId: tab.id, frameIds: [info.frameId || 0] },
        func: async (u) => {
          try {
            const b = await (await fetch(u)).blob();
            if (!/^image\//.test(b.type)) return null;
            return await new Promise((ok) => { const f = new FileReader(); f.onload = () => ok(f.result); f.onerror = () => ok(null); f.readAsDataURL(b); });
          } catch (e) { return null; }
        },
        args: [url],
      });
      if (r && r.result) return r.result;
    } catch (e) { /* página do Chrome, ou a página não deixou */ }
  }
  try {
    const resp = await fetch(url);
    const tipo = resp.headers.get("content-type") || "";
    if (resp.ok && tipo.startsWith("image/")) return paraDataUrl(new Uint8Array(await resp.arrayBuffer()), tipo);
  } catch (e) { /* o site não deixou */ }
  return null;
}

// ------------------------------------------------------------ Canva: baixou o design, escolhe o canal
// Pedido do usuário em 2026-11-16: "no Canva eu não consigo usar a extensão, não consigo mandar direto para o canal
// correto". No Canva o design não é uma imagem (são camadas na página), então o clique direito não tem o "Salvar no
// Meu dia". Agora, quando um PNG/JPG baixado do Canva termina, aparece no próprio Canva uma caixinha com os canais;
// o clique manda a imagem para o canal no Meu dia, como thumbnail feita.
const canvaPendentes = new Map();   // aba do Canva -> { url, nome }
const ehDoCanva = (u) => { try { return /(^|\.)canva\.com$/i.test(new URL(String(u).replace(/^blob:/, "")).hostname); } catch (e) { return false; } };
chrome.downloads.onChanged.addListener(async (mudou) => {
  if (!mudou.state || mudou.state.current !== "complete") return;
  const [item] = await chrome.downloads.search({ id: mudou.id });
  if (!item) return;
  const url = item.finalUrl || item.url || "";
  const nome = (item.filename || "").split(/[\\/]/).pop();
  const imagem = /^image\/(png|jpe?g|webp)/i.test(item.mime || "") || /\.(png|jpe?g|webp)$/i.test(nome);
  if (!imagem || !(ehDoCanva(url) || ehDoCanva(item.referrer || ""))) return;
  const abas = await chrome.tabs.query({ url: "https://*.canva.com/*" });
  const aba = abas.find((a) => a.active) || abas[0];
  if (!aba) return;
  canvaPendentes.set(aba.id, { url, nome });
  const [dia, canais] = await Promise.all([lerDia(), canaisDoDia()]);
  const lista = canais.map((c) => ({ id: c.id, titulo: c.titulo,
    falta: dia.videos.some((v) => v.canal === c.id && !v.thumb),
    feita: dia.thumbs.some((t) => t.canal === c.id) || dia.videos.some((v) => v.canal === c.id && v.thumb) }));
  try {
    await chrome.scripting.executeScript({ target: { tabId: aba.id }, func: escolherCanalNoCanva, args: [lista, nome] });
  } catch (e) {
    notificar("dia-thumb-erro", "Não consegui abrir a escolha do canal no Canva", "Arraste o arquivo baixado para o Meu dia.");
  }
});

// roda dentro da aba do Canva (chrome.scripting): a caixinha com os canais
function escolherCanalNoCanva(canais, nome) {
  document.getElementById("radar-canva-canal")?.remove();
  const caixa = document.createElement("div");
  caixa.id = "radar-canva-canal";
  caixa.style.cssText = "position:fixed;top:72px;right:16px;z-index:2147483647;width:300px;max-height:70vh;overflow:auto;"
    + "background:#16181d;color:#fff;border:1px solid #333;border-radius:12px;box-shadow:0 10px 30px rgba(0,0,0,.45);"
    + "font:13px/1.35 system-ui,sans-serif;padding:12px";
  const titulo = document.createElement("div");
  titulo.style.cssText = "font-weight:700;margin-bottom:4px";
  titulo.textContent = "Mandar para o Meu dia";
  const sub = document.createElement("div");
  sub.style.cssText = "color:#9aa0a6;font-size:12px;margin-bottom:8px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap";
  sub.textContent = nome || "imagem baixada";
  caixa.append(titulo, sub);
  const fechar = () => caixa.remove();
  const botao = (texto, extra, cor, acao) => {
    const b = document.createElement("button");
    b.type = "button";
    b.style.cssText = "display:flex;justify-content:space-between;gap:8px;width:100%;text-align:left;margin:4px 0;padding:8px 10px;"
      + `border-radius:8px;border:1px solid ${cor};background:#1f232b;color:#fff;cursor:pointer;font:inherit`;
    const a = document.createElement("span"); a.textContent = texto;
    b.append(a);
    if (extra) { const e = document.createElement("span"); e.textContent = extra; e.style.cssText = `color:${cor};font-size:11px;white-space:nowrap`; b.append(e); }
    b.onclick = acao;
    return b;
  };
  const mandar = (canal) => {
    caixa.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    sub.textContent = "Mandando…";
    chrome.runtime.sendMessage({ tipo: "canva-canal", canal }).then((r) => {
      sub.textContent = r && r.ok ? `✓ ${r.texto}` : `Não deu: ${(r && r.erro) || "tente arrastar o arquivo para o Meu dia"}`;
      setTimeout(fechar, r && r.ok ? 2500 : 6000);
    }).catch(() => { sub.textContent = "A extensão foi recarregada: baixe de novo."; setTimeout(fechar, 5000); });
  };
  const ordem = [...canais].sort((a, b) => (b.falta - a.falta) || (a.feita - b.feita));
  for (const c of ordem) {
    caixa.append(botao(c.titulo, c.falta ? "falta a thumbnail" : c.feita ? "já tem" : "", c.falta ? "#f5b301" : c.feita ? "#2ecc71" : "#333", () => mandar(c.id)));
  }
  caixa.append(botao("Sem canal (escolho depois)", "", "#333", () => mandar(null)));
  caixa.append(botao("Não mandar", "", "#333", fechar));
  document.body.append(caixa);
  setTimeout(() => { if (caixa.isConnected && !caixa.querySelector("button:disabled")) fechar(); }, 2 * 60 * 1000);
}

async function mandarDoCanva(abaId, canal) {
  const p = canvaPendentes.get(abaId);
  if (!p) return { erro: "não achei o download: baixe de novo" };
  let dados = null;
  try {
    const resp = await fetch(p.url);
    const tipo = resp.headers.get("content-type") || (/\.jpe?g$/i.test(p.nome) ? "image/jpeg" : "image/png");
    if (resp.ok) dados = paraDataUrl(new Uint8Array(await resp.arrayBuffer()), tipo.startsWith("image/") ? tipo : "image/png");
  } catch (e) { /* o endereço do download expirou: tenta pela página */ }
  if (!dados) dados = await baixarImagemDoMenu({ srcUrl: p.url, frameId: 0 }, { id: abaId });
  if (!dados) return { erro: "o Canva não deixou pegar a imagem: arraste o arquivo baixado para o Meu dia" };
  canvaPendentes.delete(abaId);
  const canalNome = canal ? ((await canaisDoDia()).find((c) => c.id === canal) || {}).titulo || "" : "";
  const v = await diaGuardarThumb(dados, { origem: "www.canva.com", nome: p.nome, canal, canalNome });
  return { ok: true, texto: canal ? (v ? `Thumbnail feita: ${canalNome} · "${v.titulo}"` : `Thumbnail feita: ${canalNome}`) : "Guardada no Meu dia, sem canal" };
}

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId === "dia-abrir") return abrirDia();
  const id = String(info.menuItemId);
  if (!id.startsWith(MENU_THUMB)) return;
  const canal = id.startsWith(`${MENU_THUMB}:c:`) ? id.slice(`${MENU_THUMB}:c:`.length) : null;
  const dados = await baixarImagemDoMenu(info, tab);
  if (!dados) {
    notificar("dia-thumb-erro", "Não consegui pegar essa imagem", "Abra o Meu dia e arraste a imagem (ou o arquivo baixado) para lá.");
    return;
  }
  let nome = "";
  try { nome = decodeURIComponent(new URL(info.srcUrl).pathname.split("/").pop() || ""); } catch (e) { /* blob: ou data: */ }
  const canalNome = canal ? ((await canaisDoDia()).find((c) => c.id === canal) || {}).titulo || "" : "";
  const v = await diaGuardarThumb(dados, { origem: tab && tab.url ? new URL(tab.url).hostname : "", nome, canal, canalNome });
  notificar("dia-thumb", canal ? `Thumbnail feita: ${canalNome}` : "Thumbnail guardada no Meu dia",
    canal ? (v ? `Marcada como feita em "${v.titulo}".` : "Marcada como feita no cartão do canal.") : "Escolha o canal dela no Meu dia.");
});
