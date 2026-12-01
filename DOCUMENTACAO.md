# AgenteBeneficios

Agente de atendimento de Benefícios da Magnum Tires, integrado ao WhatsApp
por meio do Baileys. O sistema combina Node.js, Python, ChromaDB, OpenAI,
RAG, gestão de contexto, atendimento humano e uma base oficial sincronizada
de planilha.

O princípio central do projeto é simples: a base oficial continua sendo a
fonte da verdade. A busca vetorial recupera os documentos mais relacionados,
a OpenAI pode ajudar a escolher e humanizar a resposta, mas nenhuma camada
pode criar uma regra de benefício que não exista no documento selecionado.

## Visão geral da arquitetura

```text
Google Sheets (fonte oficial)
    │  polling + hash + validação + delta por código
    ├──────────────► base_conhecimento.json (cache local atômico)
    └──────────────► ChromaDB (upsert/delete incremental)

Colaborador
    │
    ▼
WhatsApp / Baileys
    │
    ├── controle de conexão, QR Code e reconexão
    ├── horário comercial e fila noturna
    ├── estado operacional / atendimento humano
    ▼
Message Buffer
    │  consolida as mensagens do mesmo colaborador
    ▼
Python Bridge
    │  fila global, concorrência e timeout de processos
    ▼
BenefitsEngine (Python)
    │
    ├── ciclo de vida da memória / ConversationContext v2
    ├── compreensão conversacional OpenAI anterior ao RAG
    │   ├── resolve referências e escolhas de menu
    │   ├── separa dúvidas independentes
    │   ├── interpreta aplicação/negação da política temporária de saúde
    │   ├── pede esclarecimento sem falso fallback
    │   └── interpreta legendas sinalizadas (sem visão)
    ├── remoção de saudações e normalização
    ├── busca global vetorial no ChromaDB + lexical BM25
    ├── fusão híbrida das listas com RRF
    ├── ContextEngine para identificar continuação
    ├── segunda busca global enriquecida, quando aplicável
    ├── Reciprocal Rank Fusion (RRF)
    ├── ranking local e métricas de confiança
    ├── reranking OpenAI, apenas quando necessário
    └── humanização fundamentada na resposta oficial
    │
    ▼
Resposta enviada pelo WhatsApp
    │
    ├── supressão de resposta idêntica em janela curta
    └── ou transbordo para a Equipe de Benefícios
```

### Limites de responsabilidade

| Camada | Responsabilidade |
|---|---|
| Baileys/Node.js | conexão WhatsApp, buffer, expediente e estado operacional |
| Python | contexto semântico curto, recuperação, ranking e resposta |
| ChromaDB + BM25 | recuperação global semântica e lexical, fundida por RRF |
| OpenAI | planejar a conversa, escolher candidatos e humanizar conteúdo fundamentado |
| Planilha/base JSON | fonte oficial de perguntas, respostas, códigos e metadados |
| Analista | assumir casos em fallback e encerrar o atendimento humano |

## Fundações enterprise

### Rastreabilidade com Correlation ID

Cada atendimento consolidado recebe um UUID. O mesmo `correlation_id`
acompanha o recebimento no WhatsApp, buffer, Python Bridge, processo Python,
decisão, shadow, métricas e confirmação de envio. Procure esse valor em
`logs/node_operational.jsonl`, `logs/decisoes.jsonl`, `logs/metrics.jsonl` e
`logs/shadow_decisions.jsonl` para reconstruir uma execução ponta a ponta.

Mensagens consecutivas do mesmo buffer compartilham o ID. Depois da resposta,
uma nova conversa recebe outro ID.

### Feature flags e modos do reranker

As capacidades novas podem ser controladas sem alteração de código:

```json
{
  "feature_flags": {
    "shadow": true,
    "semantic_cache": true,
    "lexical_retrieval": true,
    "reranker": true,
    "metrics": true,
    "supervised_learning": true,
    "faq_discovery": true
  },
  "openai": {
    "decision_mode": "active"
  }
}
```

`openai.decision_mode` aceita:

- `off`: o reranker não participa; compreensão e humanização continuam
  obedecendo às próprias configurações;
- `shadow`: o pipeline local responde e a seleção OpenAI é apenas comparada e
  registrada, nunca enviada ao colaborador;
- `active`: comportamento normal, no qual a OpenAI decide somente entre os
  candidatos oficiais recebidos.

Em shadow, o log registra decisão local, decisão OpenAI, concordância,
confiança, candidatos e duração. O modo aumenta consumo da API e deve ser
usado durante períodos controlados de avaliação.

### Busca híbrida e cache semântico seguro

A recuperação independente agora é:

```text
ChromaDB/OpenAI embeddings ──┐
                            ├── RRF ── Top 8 ── ranking/reranker
BM25 sobre a base oficial ──┘
```

O BM25 usa exatamente os documentos derivados da planilha. Categoria e
palavras-chave não viram filtro rígido. O score de confiança continua na
escala semântica original; a lista lexical apenas amplia e reorganiza os
candidatos que chegam ao ranking.

O cache semântico não armazena conhecimento nem texto livre. Ele compara a
assinatura do ranking recuperado e só reutiliza um código se o líder e a
maior parte dos candidatos coincidirem e o código ainda estiver entre os dois
primeiros da consulta atual. O TTL e o grau mínimo de sobreposição ficam em
`semantic_cache`.

### Observabilidade

Além dos logs existentes, o motor produz:

- `logs/metrics.jsonl`: uma medição por decisão;
- `logs/metrics.prom`: snapshot textual compatível com coleta Prometheus;
- `logs/shadow_decisions.jsonl`: comparações exclusivas do modo shadow.

São registrados tempo vetorial, tempo lexical, reranker, humanização, OpenAI,
tempo total do Python, cache, fallback, `MATCH_REJEITADO`, erros de API e
consultas transferidas para atendimento humano. O formato JSONL pode ser
encaminhado futuramente para Grafana/Loki ou OpenTelemetry sem alterar o RAG.

### Aprendizado supervisionado e novas FAQs

Uma resposta manual do analista nunca se torna resposta oficial. Quando ela
ocorre depois de um handoff, o Node registra em
`learning/sugestoes_atendimento.jsonl`:

- pergunta original;
- resposta do analista;
- categoria e candidato sugeridos;
- atendente, data e correlation ID;
- `knowledge_type: specific_case_evidence`;
- `eligible_for_automatic_publish: false`.

O processo de descoberta agrupa padrões recorrentes dos últimos 30 dias:

```bash
.venv/bin/python python/manage_faq_suggestions.py discover
```

As sugestões ficam em `learning/faqs_sugeridos.json`. Uma aprovação ainda não
publica nada:

```bash
.venv/bin/python python/manage_faq_suggestions.py review ID \
  --approve --reviewer "Nome do responsável RH"
```

Depois da aprovação, o responsável deve incluir a FAQ revisada diretamente no
Google Sheets oficial. O polling valida e publica a alteração. O antigo
comando `publish`, que gravava no Excel local, é recusado enquanto o Google
Sheets estiver habilitado para impedir duas fontes de verdade. Rejeições e
revisões continuam registradas em `learning/faqs_auditoria.jsonl`.

Nunca use nesse comando uma justificativa individual de colaborador como se
fosse regra geral.

### Ambientes, fingerprint e diagnóstico

`AGENTE_ENV` seleciona coleções separadas:

| Ambiente | Coleção base |
|---|---|
| `development` | `beneficios_kb` |
| `test` | `beneficios_test` |
| `production` | `beneficios_prod` |

Em produção, um manifesto vetorial ausente ou incompatível bloqueia a
inicialização do bot. Reconstrua e valide o índice usando o mesmo ambiente
antes de iniciar o PM2:

```bash
AGENTE_ENV=production .venv/bin/python python/build_vector.py
AGENTE_ENV=production npm run diagnose
```

O diagnóstico precisa informar `vector_fingerprint: up_to_date`. O PM2 define
`AGENTE_ENV=production` e não reutiliza silenciosamente a coleção de
desenvolvimento.

O nome do modelo de embedding continua sendo acrescentado à coleção quando
necessário. Toda atualização grava `data/vector_index_manifest.json` com o
hash da fonte Google/base, ambiente, coleção, backend, modelo e quantidade de documentos.
O diagnóstico informa quando o fingerprint está ausente ou desatualizado; ele
não altera a planilha nem reconstrói silenciosamente o índice.

```bash
npm run diagnose
# ou
.venv/bin/python python/diagnostics.py
```

O bot executa esse preflight ao iniciar e registra o resultado. A conexão viva
do WhatsApp só pode ser confirmada depois que o socket do Baileys abrir; o
preflight valida previamente dependências, sessão persistida, Python, base,
fonte local válida, Chroma, OpenAI configurada e fingerprint.

## Fluxo de decisão do RAG

### Pergunta independente

Antes do fluxo abaixo, interceptores operacionais podem tratar áudio,
imagem sem legenda, saudação pura e a política temporária do Plano de
Saúde. Eles não alteram a recuperação global quando a mensagem segue ao RAG.

```text
Texto consolidado
    ↓
Remoção de saudações
    ↓
Normalização
    ↓
Match exato?
    ├── sim → resposta oficial, sem reranker
    └── não
         ↓
Busca global vetorial + lexical
         ↓
RRF → Top 8 candidatos
         ↓
Ranking local
         ↓
Alta confiança?
    ├── sim → candidato local
    └── não → reranker OpenAI, se disponível
         ↓
Código escolhido ou MATCH_REJEITADO
         ↓
Resposta oficial
         ↓
Humanização fundamentada, se habilitada
```

A categoria não é utilizada como filtro de recuperação. Todos os documentos
podem participar da busca global, e a categoria final é um atributo do
documento escolhido.

Cada linha da base é vetorizada com a pergunta, a resposta e seus metadados:

```text
[Categoria: ...] [Código: ...]
Pergunta: ... | Resposta: ... | Palavras-chave: ...
```

O ranking configurado atualmente utiliza:

| Sinal | Peso | Função |
|---|---:|---|
| Similaridade semântica | 78 | sinal principal do ranking |
| Apoio da intenção | 12 | ajuda a confirmar o significado |
| Conceitos/sinônimos | 7 | reforço contextual |
| Palavras-chave | 3 | apoio lexical, nunca filtro rígido |
| Match exato | 100 | decisão direta, sem reranker |

Os pesos ficam em `ranking.weights`, no
`config/settings.json`.

### Perguntas de continuação e RRF

O `ContextEngine` identifica perguntas que dependem do último assunto, por
exemplo:

```text
Usuário: Quando o meu VA é creditado?
Bot: ...
Usuário: E se cair no sábado?
```

ou:

```text
Usuário: Como incluo minha esposa no plano?
Bot: ...
Usuário: E para dependente recém-nascido?
```

Quando a continuação é válida e o contexto ainda está dentro do TTL, o motor
realiza duas recuperações:

1. Busca global usando somente a pergunta atual.
2. Busca global enriquecida com pergunta anterior, resposta oficial, código,
   categoria e nova dúvida.
3. Fusão das duas listas com Reciprocal Rank Fusion.
4. Corte novamente no `top_k`, atualmente 8 candidatos.
5. Ranking e decisão seguem normalmente.

O contexto anterior ajuda a recuperar documentos, mas não cria um filtro por
categoria. Uma mudança real de assunto ainda pode selecionar qualquer
documento da base.

## OpenAI, segurança e fallback automático

Copie o exemplo de ambiente:

```bash
cp .env.example .env
```

Informe a chave somente no `.env`:

```env
OPENAI_API_KEY=xxxxxxxxxxxxxxxx
```

Configuração principal:

```json
{
  "openai": {
    "enabled": true,
    "decision_mode": "active",
    "model": "gpt-4o-mini",
    "reranker_min_similarity": 0.10,
    "ambiguity_margin": 0.15,
    "conversation_understanding_enabled": true,
    "humanization_enabled": true,
    "humanization_model": "gpt-4o-mini"
  }
}
```

- `openai.enabled`: ativa ou desativa a integração.
- `openai.model`: modelo usado para escolher candidatos.
- `openai.reranker_min_similarity`: piso mínimo para uma pergunta ambígua
  chegar ao reranker; o padrão atual é `0.10`.
- `openai.ambiguity_margin`: diferença mínima usada junto da confiança para
  considerar o ranking local inequívoco.
- `openai.conversation_understanding_enabled`: interpreta a mensagem textual,
  eventuais legendas e o contexto recente antes da busca no RAG.
- `openai.humanization_enabled`: controla a reescrita final.
- `openai.humanization_model`: modelo da humanização.
- `openai.cache_ttl_minutes`: TTL de decisões repetidas.
- `vector_search.embedding_model`: modelo usado nos embeddings.

O reranker recebe a pergunta e os candidatos recuperados. Em uma continuação
confirmada pelo `ContextEngine`, recebe também somente o último turno oficial:
pergunta anterior, resposta oficial, código, categoria e intenção. A saída
aceita continua sendo um dos códigos fornecidos ou `MATCH_REJEITADO`.

Match exato e ranking com confiança extremamente alta não acionam o
reranker. Perguntas de baixa ou média similaridade podem chegar à OpenAI
quando ainda existe ao menos um candidato semanticamente plausível.

A camada de humanização permanece separada da seleção e recebe a pergunta e a
resposta oficial selecionada.
Ela pode adaptar tom, foco e estrutura, mas não pode inventar percentuais,
valores, prazos, coberturas, datas, e-mails, telefones, links ou regras. A
validação determinística rejeita conteúdo não fundamentado e retorna
automaticamente ao texto oficial.

Se a chave estiver ausente, a integração estiver desligada, ocorrer timeout
ou a API estiver indisponível, o agente continua funcionando com o RAG local.

### Compreensão conversacional antes do RAG

Perguntas oficiais exatas preservam o caminho rápido, exceto quando a política
temporária do Plano de Saúde precisa primeiro interpretar a relação semântica
da mensagem. Nas demais mensagens, a camada recebe o texto consolidado e até
três turnos recentes e retorna somente um plano estruturado:

- `SEARCH_RAG`: reescreve referências como “esse”, “ele” ou “o primeiro” em
  uma consulta autossuficiente; duas dúvidas podem virar consultas separadas.
- `ASK_CLARIFICATION`: faz uma pergunta curta quando falta produto, problema
  ou referência segura. Não ativa fallback nem pausa o bot.
- `SOCIAL_SUCCESS`: reconhece agradecimento, resolução ou encerramento e não
  consulta a base.
- `NO_RESPONSE`: reconhece comunicados internos, atualizações operacionais e
  coordenação entre colegas sem pergunta ou pedido. O Python marca
  `suppress_response`, e o Node não chama `sendMessage`.
- `HUMAN_HANDOFF`: usado quando a solicitação continuar incompreensível mesmo
  com o contexto recente.

Para a política temporária de saúde, a mesma chamada também devolve
`health_transition_relation`:

- `APPLIES`: a mensagem realmente trata da transição/mudança;
- `EXCLUDED`: o colaborador nega ou corrige essa relação;
- `UNRELATED`: não há relação com a transição;
- `UNCLEAR`: não é seguro confirmar nem negar.

Essa classificação resolve variações como “isso não me afeta”, “não foi a
minha unidade” e “fiquei de fora dessa” sem exigir uma frase literal cadastrada.
As frases de exclusão do `settings.json` permanecem apenas como contingência
quando a OpenAI estiver desativada ou indisponível.

`SOCIAL_SUCCESS` exige uma expressão textual explícita, como “deu certo”,
“consegui” ou “muito obrigada”. A IA não pode inferir satisfação a partir de
mensagens declarativas sobre contratos, validações, deslocamentos ou rotinas
da equipe. Esses eventos também não entram no histórico semântico, evitando
contaminação das próximas dúvidas.

Essa camada não responde regras de benefícios. Valores, prazos, coberturas,
procedimentos e contatos continuam vindo exclusivamente dos candidatos
oficiais recuperados pelo RAG.

As perguntas de esclarecimento também são protegidas por grounding. A OpenAI
decide se falta contexto e pode identificar o benefício, mas a aplicação redige
a pergunta usando `conversation.topic_clarification_template`. Assim, nomes de
operadoras, planos ou produtos que o colaborador não informou não podem ser
acrescentados durante o esclarecimento.

Escolhas de menu ficam temporariamente em `ConversationContext.pending_topic`.
A mensagem seguinte é combinada com esse tópico sem substituir nem resumir o
texto original do colaborador; negações, valores e sintomas são preservados.
O tópico pendente é removido depois de uma resposta oficial, conclusão social,
reset por inatividade ou liberação do atendimento humano.

O agente não pode entrar em ciclos de confirmação. O limite configurado em
`conversation.max_clarification_turns` é `1`: depois de uma pergunta de
esclarecimento, a próxima mensagem é combinada com `pending_question` e
`pending_topic` e segue obrigatoriamente para o RAG. Se nenhum documento
oficial for adequado, o atendimento é encaminhado ao analista em vez de fazer
novas perguntas equivalentes.

### Política temporária do Plano de Saúde

Enquanto `temporary_health_transition.enabled` estiver ativo, mensagens
potencialmente relacionadas ao Plano de Saúde são avaliadas antes do RAG. Se
houver menção explícita ou contexto recente de saúde, a camada de compreensão
classifica semanticamente se a política se aplica ou foi negada.

Uma negação `EXCLUDED` sempre vence palavras-chave e o turno anterior. Ela é
persistida em `ConversationContext.health_transition_excluded_at` por 15
minutos, no mesmo fuso e janela do contexto de continuação. Uma solicitação
posterior explicitamente relacionada à mudança pode reativar a política.

Se a OpenAI estiver indisponível, o classificador local e as frases de
contingência mantêm o fluxo funcional. A resposta configurada em
`temporary_health_transition.message` é registrada no contexto, mas não é
tratada como um documento encontrado no ChromaDB.

As decisões usam `POLICY_APPLIED`, nunca `MATCH_EXATO` artificial:

| Caminho | Fonte | Confiança configurada |
|---|---|---:|
| classificação OpenAI `APPLIES` | `temporary_health_transition_semantic` | 0,90 |
| contingência determinística | `temporary_health_transition` | 0,75 |

Continuações dentro do TTL, como “Como faço para trocar?”, podem receber a
mesma orientação. Uma categoria nova explícita, como VA ou VT, encerra essa
continuidade e segue normalmente para seu próprio fluxo.

O benchmark considera essa política um resultado correto quando o código
esperado pertence à categoria `plano_saude`, mesmo que não exista candidato
vetorial na resposta, pois a política deliberadamente antecede a recuperação.

### Imagens sem visão computacional

O projeto não envia nem analisa os bytes da imagem. O Baileys converte o
anexo em `[imagem_enviada]` e acrescenta a legenda, quando existente.

- Imagem sem legenda: solicita ao colaborador uma breve explicação e não
  aciona fallback.
- Imagem com agradecimento ou confirmação de sucesso: a camada de compreensão
  encerra cordialmente sem pesquisar no RAG.
- Imagem com dúvida na legenda: somente o texto interpretado segue para a
  busca global e para a resposta oficial.
- Legenda que continuar incompreensível mesmo com o contexto recente:
  transborda para o analista.

Na ausência da OpenAI, uma classificação local conservadora mantém o fluxo
funcional e nunca tenta adivinhar o conteúdo visual.

## Gestão de memória e contexto — schema v2

A memória foi separada em três responsabilidades para evitar que histórico
antigo contamine perguntas novas.

### 1. Estado operacional

Mantido pelo Node.js no `ConversationManager`.

Exemplos:

- `NORMAL`
- `BOT_RESPONDENDO`
- `AGUARDANDO_ANALISTA`
- `EM_ATENDIMENTO`
- `FINALIZADO`

O Node é a autoridade para atendimento humano. Por isso,
`AGUARDANDO_ANALISTA` e `EM_ATENDIMENTO` não expiram pelo TTL genérico do
Python. Esses estados só são liberados pelas regras do fluxo humano, como
reação do analista, comando de retomada ou encerramento automático.

No Node, `AGUARDANDO_ANALISTA` possui ainda uma trava de segurança configurada
por `human_handoff.pause_hours` (24 horas). `EM_ATENDIMENTO` usa o prazo
específico contado da última resposta do analista e não o TTL semântico do
Python.

### 2. Contexto semântico curto

Mantido no `ConversationContext` do Python e persistido em
`data/conversations/`.

O schema v2 registra:

- `last_user_activity_at`: última atividade recebida do colaborador;
- `last_resolved_at`: momento da última resposta oficial resolvida;
- `last_category` e `last_intent_id`;
- `last_candidate_code`;
- `last_user_question`;
- `pending_topic`, `pending_question` e `clarification_turns`;
- `health_transition_excluded_at`: negação temporária da política de saúde;
- últimos turnos da conversa.

Arquivos antigos que ainda possuam `last_interaction` são lidos
automaticamente e migrados no próximo salvamento.

### 3. Histórico de auditoria

Cada turno semântico recente registra:

- pergunta original;
- resposta entregue;
- resposta oficial;
- código do documento;
- categoria e intenção;
- resultado do match;
- timestamp.

O contexto persistido mantém uma janela curta, atualmente de 5 turnos. A
auditoria operacional mais ampla permanece nos logs estruturados do Node e do
motor Python.

### Regras de expiração

```json
{
  "conversation": {
    "inactivity_reset_minutes": 240,
    "followup_context_ttl_minutes": 15,
    "reset_on_local_day_change": true,
    "timezone": "America/Recife",
    "persisted_retention_days": 30,
    "history_max_turns": 5,
    "rrf_k": 60
  }
}
```

- `inactivity_reset_minutes`: limpa uma sessão sem estado humano após o
  período de inatividade; atualmente 240 minutos (4 horas).
- `followup_context_ttl_minutes`: limita por quanto tempo a resposta anterior
  pode enriquecer uma pergunta de continuação.
- `reset_on_local_day_change`: impede que o contexto semântico de ontem
  contamine a primeira dúvida do dia seguinte.
- `timezone`: fuso usado na comparação da virada do dia.
- `persisted_retention_days`: remove arquivos de conversa antigos.
- `history_max_turns`: tamanho máximo da janela persistida.
- `rrf_k`: constante de suavização do Reciprocal Rank Fusion.

A manutenção da retenção é executada no máximo uma vez por dia e remove
sessões cuja última atividade excedeu 30 dias.

## Horário comercial e fila fora de expediente

O expediente é controlado antes do Message Buffer e antes do Python:

```json
{
  "business_hours": {
    "enabled": true,
    "timezone": "America/Recife",
    "weekdays": [1, 2, 3, 4, 5],
    "start_time": "08:00",
    "end_time": "18:00",
    "pending_max_age_hours": 24,
    "queue_check_seconds": 60
  }
}
```

Com a configuração atual:

- segunda a sexta;
- das 08:00 até 18:00, inclusive;
- 18:01 até 07:59 é considerado fora de expediente;
- sábados e domingos também ficam fora do expediente.

### Comportamento fora do expediente

1. A mensagem é persistida em `data/off_hours_queue.json`.
2. O bot envia o aviso configurado em `business_hours.notice_message`.
3. O aviso é enviado uma única vez por colaborador para a próxima abertura.
4. O Message Buffer não é acionado.
5. O Python, o RAG e a OpenAI não são chamados.
6. A mensagem noturna não cria fallback nem ativa atendimento humano.

Na abertura do expediente, a fila verifica as mensagens das últimas 24 horas.
A conversa só é processada se a última interação registrada tiver vindo do
colaborador. Se a última mensagem for do analista, o item é descartado para
evitar resposta automática sobre uma conversa já atendida.

O período, os dias, o fuso, a retenção da fila e o texto do aviso são
configuráveis em `business_hours`.

## Message Buffer

O buffer apenas consolida mensagens; ele não classifica intenções.

```text
Oi
Bom dia
Tudo bem?
Meu VA não caiu.
```

Após `message_buffer.wait_seconds`, o Python recebe um único texto. Somente
então as saudações são separadas da dúvida efetiva. Se o lote contiver apenas
saudações, o agente envia a mensagem de boas-vindas sem executar o RAG.

O processamento é serial por usuário. Mensagens adicionais recebidas enquanto
o Python ainda calcula uma resposta são incorporadas ao texto consolidado; o
resultado provisório é substituído e somente a resposta final é enviada.
Usuários diferentes podem utilizar a concorrência global do Python Bridge.

Como última barreira contra corridas, o Node normaliza a resposta automática e
suprime texto exatamente igual enviado ao mesmo colaborador dentro de
`whatsapp.duplicate_response_window_seconds` (90 segundos). Cada ocorrência
gera `duplicate_response_suppressed`; essa proteção não substitui a correção
da causa raiz no buffer ou no motor. A janela fica em memória e recomeça quando
o processo Node é reiniciado.

### Menu de boas-vindas

A mensagem fica em `knowledge/greetings.json`. O menu atual apresenta:

1. Vale-Alimentação;
2. Vale-Transporte;
3. Plano de Saúde;
4. Plano Odontológico.

RH não aparece mais como opção numerada. Perguntas livres sobre RH ainda
podem ser analisadas pela base oficial quando o colaborador as escreve com
suas próprias palavras.

## Atendimento humano

O fallback altera o estado para `AGUARDANDO_ANALISTA`. Enquanto a conversa
estiver em `AGUARDANDO_ANALISTA` ou `EM_ATENDIMENTO`, novas mensagens não
acionam a IA.

Uma resposta manual enviada pelo analista usando o WhatsApp:

1. muda ou mantém o estado em `EM_ATENDIMENTO`;
2. registra `lastAnalystMessageAt`;
3. reinicia o prazo de inatividade do atendimento humano.

O Baileys pode identificar a mesma conversa como número telefônico
(`@s.whatsapp.net`) ou LID (`@lid`). O módulo `jid_identity.js` persiste a
relação fornecida pelos contatos/eventos do WhatsApp e usa uma identidade
canônica no `ConversationManager`. Assim, uma resposta manual registrada no
JID telefônico também bloqueia mensagens posteriores recebidas como LID.

As saídas automáticas recentes também são rastreadas em disco. Após uma
reinicialização, o bot consegue distinguir seu próprio texto recuperado do
histórico de uma mensagem realmente escrita pelo analista. Mensagens manuais
recentes recuperadas pelo Baileys restauram `EM_ATENDIMENTO` antes que novos
lotes sejam processados.

O analista pode liberar o bot:

- reagindo com `✅` à última mensagem do colaborador em atendimento;
- usando um comando configurado, como `#fechar` ou `#voltarbot`;
- aguardando o encerramento automático configurado.

```json
{
  "human_attendance": {
    "auto_finalize_after_minutes": 240,
    "acknowledgement_finalize_after_minutes": 3
  }
}
```

O prazo principal sempre é contado a partir da última resposta do analista.
Atualmente ele está configurado em 240 minutos (4 horas); cada nova resposta
manual do analista reinicia integralmente esse contador.
Mensagens como “obrigado”, “valeu”, “perfeito” ou “resolvido” tornam a
conversa candidata ao encerramento curto. Uma nova mensagem relevante do
colaborador cancela o encerramento curto.

Ao finalizar, o Node limpa o contexto Python e volta o usuário para `NORMAL`
sem enviar uma mensagem adicional.

## Estabilidade e execução contínua

### Gerenciamento do socket

O `WhatsAppConnectionManager` mantém uma única geração ativa do socket. Ao
substituir uma conexão:

- remove os listeners do socket anterior;
- invalida eventos de gerações antigas;
- evita tentativas de conexão simultâneas;
- trata erros dos handlers sem encerrar silenciosamente o fluxo;
- agenda reconexão para fechamentos, perdas de conexão e falhas de criação.

A reconexão usa backoff exponencial:

```json
{
  "whatsapp": {
    "reconnect_initial_delay_seconds": 2,
    "reconnect_max_delay_seconds": 60,
    "reconnect_backoff_factor": 2,
    "version_refresh_cooldown_seconds": 300,
    "connection_stale_after_seconds": 90
  }
}
```

Eventos de fechamento como `restartRequired`, `timedOut`, `connectionLost` e
outros motivos do Baileys entram no mesmo ciclo controlado de reconexão. Em
caso de logout/401, a pasta de autenticação é removida e um novo QR Code é
gerado.

Quando o servidor responde com status 405, a versão do protocolo armazenada
em cache é invalidada e consultada novamente antes da reconexão. O cooldown
evita consultas excessivas durante uma indisponibilidade prolongada e elimina
a dependência de reiniciar manualmente o processo apenas para atualizar essa
versão.

O arquivo `data/agente_beneficios.pid` impede duas instâncias simultâneas, que
poderiam causar `connectionReplaced` e duplicação de listeners.

### Health Monitor

O `node/health_monitor.js` registra snapshots periódicos contendo:

- status e geração do socket;
- tentativas e timer de reconexão;
- quantidade de listeners;
- uso de memória RSS e heap;
- tempo desde a última mensagem recebida e enviada;
- processos Python ativos e enfileirados;
- buffers ativos, em processamento e atrasados;
- estados do `ConversationManager`;
- fila fora de expediente;
- timers e handles ativos.

Recuperações automáticas disponíveis:

- reconectar socket desconectado sem retry pendente;
- recuperar conexão presa em `connecting` ou `qr`;
- corrigir estado `open` sem socket real;
- reconstruir conexão com quantidade inconsistente de listeners;
- finalizar buffers atrasados;
- liberar estados de processamento presos;
- podar sessões normais e trackers expirados.

As decisões são gravadas como `health_snapshot` e `health_recovery` em
`logs/node_operational.jsonl`.

### Python Bridge

O Bridge aplica limites globais antes de criar subprocessos Python:

```json
{
  "python_bridge": {
    "timeout_seconds": 30,
    "reset_timeout_seconds": 10,
    "kill_grace_seconds": 2,
    "max_concurrent_processes": 4,
    "max_output_bytes": 1048576
  }
}
```

- no máximo 4 processos Python simultâneos;
- chamadas excedentes aguardam em uma fila;
- timeout padrão de 30 segundos;
- envio de `SIGTERM` ao exceder o timeout;
- envio de `SIGKILL` após 2 segundos se o filho continuar ativo;
- remoção do processo concluído do monitor;
- limite de saída para evitar consumo ilimitado de memória;
- fallback seguro quando o Python falha.

## Instalação

Requisitos:

- Python 3.10 ou superior;
- Node.js 18 ou superior;
- npm;
- PM2 opcional para produção.

```bash
python3 -m venv .venv
.venv/bin/pip install -r python/requirements.txt
cd node
npm install
cd ..
```

## Sincronização da base oficial

A fonte oficial de verdade é o Google Sheets `chatbot benefícios`, aba
`Página1`. O arquivo `data/base_conhecimento.json` é uma cópia local publicada
automaticamente e utilizada pelo chatbot. O Excel local permanece somente por
compatibilidade administrativa; editar o Excel não atualiza a fonte oficial.

| Campo | Obrigatório | Aliases aceitos |
|---|---:|---|
| `codigo` | sim | `code`, `id`, `document_id` |
| `categoria` | sim | `category` |
| `pergunta` | sim | `question`, `duvida` |
| `resposta` | sim | `answer` |
| `palavras_chave` | não | `keywords`, `keyword`, `tags` |
| `intent_id` | não | `intent`, `id_intencao`, `intencao_id` |

Configure a origem em `.env` (os valores não são secretos):

```env
GOOGLE_SHEETS_URL="https://docs.google.com/spreadsheets/d/1EZZTP6ObBFLmBAcDNF1EjZb2y86EjS363eNknbB_onY/edit?gid=0#gid=0"
GOOGLE_SHEETS_GID=0
GOOGLE_SHEETS_WORKSHEET=Página1
GOOGLE_SHEETS_AUTH_MODE=public
```

A planilha atual permite exportação pública somente leitura; somente pessoas
autorizadas pelo Google podem editá-la. Para retirar a leitura pública em
produção, crie uma conta de serviço com acesso de leitor à planilha e use:

```env
GOOGLE_SHEETS_AUTH_MODE=service_account
GOOGLE_SERVICE_ACCOUNT_JSON=/caminho/fora/do/repositorio/google-service-account.json
```

O JSON também pode ser fornecido diretamente pela variável de ambiente. Nunca
grave a chave privada no código, em `settings.json` ou no Git. Em Cloud Run,
prefira não criar chave JSON: execute o serviço com a própria conta de serviço
compartilhada na planilha e deixe `GOOGLE_SERVICE_ACCOUNT_JSON` vazio. Nesse
caso, a aplicação usa as credenciais padrão do ambiente. O escopo usado pela
aplicação é somente `spreadsheets.readonly`.

Para o ambiente Magnum, a conta de serviço prevista é:

```text
agentebeneficio@ia-magnumtires-prod.iam.gserviceaccount.com
```

O bot verifica a planilha no startup e, depois, automaticamente a cada 30 segundos. Esse
intervalo é configurado em `google_sheets.poll_interval_seconds` no
`config/settings.json`.

```text
Google Sheets
  ↓ download somente leitura + SHA-256
hash igual → encerra sem escrever, indexar ou chamar OpenAI
  ↓ hash diferente
normalização das seis colunas
  ↓
validação integral da nova versão
  ├─ inválida → rejeita e mantém JSON/Chroma anteriores
  └─ válida
       ↓ compara por codigo
       + adicionados / ~ alterados / - removidos
       ↓
       ChromaDB incremental
       ↓
       publicação atômica do JSON + manifesto
```

Somente documentos adicionados ou alterados geram embeddings. Documentos
inalterados não são enviados novamente à OpenAI; códigos removidos são
excluídos diretamente da coleção. Os índices locais BM25/TF-IDF são
reconstruídos em memória, pois não geram custo externo.

Há duas travas contra concorrência: o monitor Node nunca abre duas verificações
simultâneas e o worker Python usa `data/google_sheets_sync.lock`. Se o Google
estiver indisponível, o erro é registrado e o WhatsApp continua usando a
última base válida.

Logs e estado:

- `logs/google_sheets_sync.jsonl`: início, hashes, resultado, delta e tempo;
- `logs/relatorio_sincronizacao.json`: validação detalhada mais recente;
- `data/google_sheets_sync_state.json`: hash da última versão válida;
- `data/vector_index_manifest.json`: fingerprint da base e índice.

O comando abaixo é apenas diagnóstico manual; não é necessário para a rotina:

```bash
.venv/bin/python python/google_sheets_sync.py
```

Uma linha é publicada somente se código, categoria, pergunta e resposta forem
válidos, se não houver códigos duplicados e se a categoria existir. O
`intent_id` pode se repetir e pode ficar vazio quando o extrator local consegue
inferi-lo; a identidade estável de cada documento é sempre `codigo`.

### Compatibilidade dos comandos administrativos

`python/sync_base.py` e `python/update_knowledge.py` continuam disponíveis,
mas agora verificam o Google Sheets. A publicação direta do Excel é bloqueada
enquanto `google_sheets.enabled=true`, impedindo duas fontes de verdade.

Para reconstruir apenas o índice vetorial:

```bash
.venv/bin/python python/build_vector.py
```

Sempre reconstrua o índice após trocar o provedor, modelo ou dimensões de
embedding.

### Captura para aprendizado e revisão

O `LearningService` não treina a OpenAI e não altera automaticamente a base
oficial:

- fallbacks produzidos ao final do fluxo RAG são registrados em
  `learning/perguntas_nao_encontradas.json` com os três candidatos mais
  próximos; handoffs antecipados por interceptores não passam por esse ponto;
- respostas concluídas pelo RAG geram métricas em
  `logs/respostas_aprendizado.json`;
- `fila_revisao.json` e `perguntas_aprovadas.json` possuem métodos de gravação,
  mas ainda não estão conectados a uma interface ou fluxo de aprovação.

Conteúdo capturado só deve virar conhecimento depois de revisão humana,
inclusão no Google Sheets oficial e sincronização automática. Isso
evita que um fallback ou uma escolha errada se transforme automaticamente em
regra de benefício.

## Execução

### WhatsApp

```bash
cd node
npm start
```

Na primeira execução, leia o QR Code em WhatsApp → Aparelhos conectados. A
sessão é salva em `node/auth_info_baileys/`.

O diretório da sessão pode ser alterado por variável de ambiente:

```env
BAILEYS_AUTH_DIR=/mnt/baileys-auth
```

Em Cloud Run, use esse caminho com disco efêmero para que a sessão exista
somente enquanto a instância estiver viva.

### CLI do motor Python

```bash
.venv/bin/python python/cli_respond.py usuario_teste \
  "Meu VA não caiu este mês"
```

### Servidor Python permanente

O `python/server.py` mantém uma instância do `BenefitsEngine` em memória e
também utiliza a persistência em disco.

Instale as dependências opcionais caso ainda não estejam disponíveis:

```bash
.venv/bin/pip install fastapi uvicorn
```

Inicie somente na interface local:

```bash
.venv/bin/uvicorn python.server:app --host 127.0.0.1 --port 8000
```

Perguntar:

```http
POST /ask
Content-Type: application/json

{
  "user_id": "usuario_teste",
  "message": "Meu VA não caiu"
}
```

Limpar memória curta e arquivo persistido da sessão:

```http
POST /reset
Content-Type: application/json

{
  "user_id": "usuario_teste"
}
```

O endpoint `/reset` limpa o contexto do Python e retorna o estado `NORMAL`.
Ele não deve ser usado isoladamente para alterar o estado operacional do
Node. Em produção, o Node continua sendo a autoridade do atendimento humano.

O servidor não possui autenticação própria e não deve ser exposto diretamente
à internet.

## Execução local persistente com PM2

O PM2 mantém o bot em segundo plano sem depender do terminal ou do VS Code,
reinicia o processo após falhas e restaura a aplicação quando o sistema
operacional inicia.

Isso não transforma o computador em um serviço externo: se ele estiver
desligado, suspenso, hibernando ou sem internet, o WhatsApp não responderá.
Para disponibilidade real durante 24 horas por dia, o computador precisa
permanecer ligado e conectado.

### O que foi preparado no projeto

O `ecosystem.config.cjs` define:

- exatamente uma instância em modo `fork`;
- reinício automático após falha;
- atraso e backoff entre falhas consecutivas;
- `watch` desativado para impedir sockets duplicados durante edições;
- reinício ao ultrapassar 500 MB de memória;
- 15 segundos para encerramento gracioso;
- logs PM2 separados em `logs/pm2-out.log` e `logs/pm2-error.log`;
- diretório de trabalho fixado na raiz do projeto.

O Health Monitor continua responsável por problemas internos do socket,
listeners e buffers. O PM2 atua em outro nível: recupera o processo Node
quando ele realmente encerra.

### Primeiro login do WhatsApp

Antes de instalar a inicialização automática, execute uma vez:

```bash
npm run bot
```

Leia o QR Code e confirme que a conexão abriu. Encerre com `Ctrl+C`. A sessão
fica preservada em `node/auth_info_baileys/` e será reutilizada pelo PM2 após
reinicializações. Um novo QR Code só deve ser necessário em logout, revogação
da sessão pelo WhatsApp ou remoção dessa pasta.

### Instalação do PM2

```bash
npm install --global pm2
```

Para iniciar usando a configuração versionada:

```bash
npm run bot:pm2:start
npm run bot:pm2:save
```

### Inicialização automática no Linux

Execute:

```bash
./node/scripts/install_autostart_linux.sh
```

O script inicia o bot, salva a lista do PM2 e executa `pm2 startup`. O PM2
mostrará um comando com `sudo` específico para o usuário e para o sistema.
Copie e execute esse comando e finalize com:

```bash
pm2 save
```

Em distribuições com systemd, o serviço do PM2 será carregado durante a
inicialização, mesmo sem abrir o VS Code.

### Inicialização automática no Windows

Abra o PowerShell com permissão para registrar tarefas e execute:

```powershell
powershell -ExecutionPolicy Bypass -File `
  .\node\scripts\install_autostart_windows.ps1
```

O script:

1. inicia o bot pelo `ecosystem.config.cjs`;
2. executa `pm2 save`;
3. cria a tarefa `AgenteBeneficios-PM2` no Agendador de Tarefas;
4. executa `pm2 resurrect` após o login do usuário atual.

No Windows, essa implementação restaura o bot ao entrar na conta configurada.
Ela não executa antes do login nem enquanto o computador estiver desligado.

### Operação diária

```bash
npm run bot:pm2:status
npm run bot:pm2:logs
npm run bot:pm2:restart
npm run bot:pm2:stop
npm run bot:pm2:start
npm run bot:pm2:save
```

Também é possível usar diretamente:

```bash
pm2 status
pm2 logs agente-beneficios
pm2 describe agente-beneficios
```

O processo continua em segundo plano depois que o terminal e o VS Code são
fechados. `pm2 status` deve mostrar `agente-beneficios` como `online`.

### Atualização controlada

Não use `--watch` em produção. Alterações de arquivo não devem criar uma nova
instância enquanto a anterior ainda possui o socket e o arquivo PID.

Para atualização comum:

```bash
pm2 stop agente-beneficios
git pull
cd node && npm install && cd ..
.venv/bin/pip install -r python/requirements.txt
.venv/bin/python -m pytest -q
cd node && npm test && cd ..
pm2 start ecosystem.config.cjs --only agente-beneficios --update-env
pm2 save
```

O `pm2 stop` envia sinal de encerramento, permitindo que o bot limpe timers,
listeners, conexão e arquivo PID antes da nova instância. Se a atualização não
alterar dependências, use `pm2 restart agente-beneficios --update-env`.

### Limitações da persistência local

- computador desligado ou suspenso: bot indisponível;
- queda de energia: o bot retorna apenas quando o sistema iniciar novamente;
- Windows: restauração ocorre após o login do usuário configurado;
- falha de internet: Baileys tenta reconectar, mas não pode responder offline;
- logout do WhatsApp: a autenticação é removida e será necessário ler novo QR;
- PM2 não substitui backup da pasta de autenticação, `.env`, base e logs;
- atualizações devem usar parada/reinício controlado, nunca duas instâncias.

### Docker e Docker Compose

O empacotamento preserva Node, Python e Baileys e monta autenticação, dados,
logs e aprendizado como volumes persistentes:

```bash
docker compose build
docker compose up -d
docker compose logs -f agente-beneficios
```

O serviço é configurado com uma única réplica. Nunca suba simultaneamente a
instância PM2 e a instância Docker usando a mesma sessão do WhatsApp. Docker
facilita deploy e isolamento, mas não mantém o bot ativo se a máquina física
for desligada. Para disponibilidade real 24/7 ainda é necessário um host que
permaneça ligado.

O workflow `.github/workflows/ci.yml` instala Python e Node, executa as duas
suítes e o benchmark antes de aceitar um deploy. Segredos como `.env`, sessão
Baileys e dados operacionais não são incluídos na imagem nem no Git.

### Cloud Run com painel e sessão efêmera

O bot também inicia um painel HTTP quando a variável `PORT` está definida. Esse
painel é o app operacional do Agente Benefício: mostra o status do WhatsApp,
controla acesso por perfil e permite que administradores visualizem o QR Code
de pareamento.

Perfis:

- `APP_ADMIN_EMAILS`: administradores, podem ver o QR Code e reiniciar a sessão.
- `APP_USER_EMAILS`: usuários liberados somente para consulta.
- `APP_ALLOWED_DOMAIN`: libera todo o domínio informado como perfil `usuario`.

O e-mail autenticado é lido dos headers `X-Goog-Authenticated-User-Email`,
`X-Forwarded-Email`, `X-User-Email` ou `X-Magnum-User-Email`. Em produção, o
serviço deve ficar atrás do portal/proxy corporativo ou autenticação do Google.

Deploy sugerido para HML/DEV:

```bash
gcloud beta run deploy agentebeneficio \
  --project=ia-magnumtires-prod \
  --region=southamerica-east1 \
  --source=. \
  --execution-environment=gen2 \
  --service-account=agentebeneficio@ia-magnumtires-prod.iam.gserviceaccount.com \
  --no-allow-unauthenticated \
  --min-instances=1 \
  --max-instances=1 \
  --cpu=1 \
  --memory=2Gi \
  --no-cpu-throttling \
  --set-env-vars=AGENTE_ENV=development,GOOGLE_SHEETS_AUTH_MODE=service_account,GOOGLE_SHEETS_URL=https://docs.google.com/spreadsheets/d/1EZZTP6ObBFLmBAcDNF1EjZb2y86EjS363eNknbB_onY/edit?gid=0#gid=0,GOOGLE_SHEETS_GID=0,GOOGLE_SHEETS_WORKSHEET=Página1,BAILEYS_AUTH_DIR=/mnt/baileys-auth,APP_BASE_PATH=/agentebeneficio,APP_ADMIN_EMAILS=rvasconcelos@magnumtires.com.br,APP_ALLOWED_DOMAIN=magnumtires.com.br \
  --add-volume=name=baileys-auth,type=ephemeral-disk,size=10Gi \
  --add-volume-mount=volume=baileys-auth,mount-path=/mnt/baileys-auth
```

Se houver chave OpenAI no Secret Manager, acrescente
`--set-secrets=OPENAI_API_KEY=openai-api-key:latest`. Sem esse segredo, o app
permanece operacional com o fallback local registrado no diagnóstico.

O disco efêmero não é bucket. Ele fica no filesystem da instância do Cloud Run
e é removido quando a instância é encerrada, recriada ou escalada para zero.
Como o WhatsApp/Baileys não deve rodar em duas instâncias com a mesma sessão,
mantenha `--max-instances=1`.

## Testes

Suíte Python completa:

```bash
.venv/bin/python run_tests.py
```

Ou:

```bash
.venv/bin/python -m pytest -q
```

Testes Node:

```bash
cd node
npm test
```

Esse script executa buffer, expediente, bot, atendimento humano, estabilidade,
recursos enterprise e PM2.

Testes específicos importantes:

```bash
# Memória, TTL, meia-noite, RRF, retenção e migração
.venv/bin/python -m pytest -q tests/test_conversation_memory.py

# Reconexão, concorrência, timeout e Health Monitor
node node/tests/stability.test.js

# Horário comercial e fila noturna
node node/tests/business_hours.test.js

# Correlation ID, shadow, BM25, cache e aprendizado supervisionado
.venv/bin/python -m pytest -q tests/test_enterprise_features.py
node node/tests/enterprise_features.test.js

# Benchmark
.venv/bin/python benchmark/run_benchmark.py
```

### Estado conhecido da qualidade

Na última execução registrada em 31/07/2026:

- 87 testes Python passaram;
- 2 gates falharam por qualidade já conhecida do benchmark;
- precisão medida: 81,58%;
- meta configurada: 90%;
- a trava de regressão aponta quatro perguntas históricas de baixa
  similaridade.

Portanto, atualmente `pytest` retorna código diferente de zero por esses dois
gates. A suíte Node passa integralmente. Esse débito deve ser tratado como
trabalho de qualidade de recuperação/base, e não ocultado reduzindo a meta.

## Logs e auditoria

| Arquivo | Conteúdo |
|---|---|
| `logs/node_operational.jsonl` | ciclo Node, WhatsApp, buffer, Python, envio, reconexão e health |
| `logs/motor_decisoes.log` | pergunta, candidatos, scores, escolha, OpenAI/cache e tempo |
| `logs/decisoes.jsonl` | decisões estruturadas e candidatos |
| `logs/respostas_aprendizado.json` | respostas escolhidas e segundo/terceiro candidatos |
| `logs/benchmark_report.json` | resultado do benchmark |
| `logs/relatorio_sincronizacao.json` | validação e sincronização da base |

Eventos operacionais importantes:

```text
message_received
buffer_started
buffer_finished
buffer_merged_during_processing
pipeline_response_superseded
pipeline_response_suppressed
duplicate_response_suppressed
analyst_manual_message_detected
jid_alias_linked
conversation_aliases_merged
python_started
python_finished
whatsapp_send_started
whatsapp_send_confirmed
whatsapp_connection_update
whatsapp_reconnect_scheduled
health_snapshot
health_recovery
```

Erros são serializados com nome, mensagem, código e stack trace em
`logs/node_operational.jsonl`.

Fontes de decisão comuns:

| Fonte | Significado |
|---|---|
| `exact` | pergunta idêntica à base; reranker não chamado |
| `rag_high_confidence` | ranking local inequívoco |
| `openai` | OpenAI escolheu ou rejeitou um candidato |
| `openai_cache` | decisão repetida recuperada do cache |
| `rag_openai_fallback` | API falhou e o RAG local foi preservado |
| `conversation_understanding` | ação conversacional estruturada |
| `conversation_understanding_multi` | resposta composta para mais de uma dúvida |
| `temporary_health_transition_semantic` | política de saúde aplicada pela classificação semântica |
| `temporary_health_transition` | política de saúde aplicada pela contingência local |
| `rag_low_similarity` | pertinência insuficiente |
| `rag_no_candidates` | recuperação não produziu candidatos utilizáveis |
| `rag_domain_rejected` | pergunta fora do domínio |
| `rag_intent_conflict` | documento não sustenta a intenção detectada |

## Estrutura de arquivos principais

```text
config/
└── settings.json                    configurações centrais

ecosystem.config.cjs                  processo persistente do PM2
Dockerfile / docker-compose.yml       empacotamento com volumes persistentes
.github/workflows/ci.yml              regressão automática antes do deploy

node/
├── bot.js                           pipeline do WhatsApp
├── login_wpp.js                     QR, socket e reconexão
├── jid_identity.js                  unifica JID telefônico e LID
├── message_buffer.js                consolidação e fila por usuário
├── conversation_manager.js          estado operacional e atendimento humano
├── business_hours.js                expediente e fila noturna
├── python_bridge.js                 subprocessos, concorrência e timeout
├── health_monitor.js                diagnóstico e recuperação automática
├── operational_logger.js            logs JSONL e serialização de erros
├── correlation_context.js           ID ponta a ponta por atendimento
├── supervised_learning_capture.js   evidências humanas não oficiais
├── startup_diagnostics.js           preflight não destrutivo
├── knowledge_sync_monitor.js        polling do Google Sheets sem sobreposição
├── scripts/
│   ├── install_autostart_linux.sh   PM2 + inicialização no Linux
│   └── install_autostart_windows.ps1 PM2 + tarefa no Windows
└── tests/
    ├── stability.test.js            estabilidade 24/7
    ├── business_hours.test.js        expediente e fila noturna
    ├── message_buffer.test.js        consolidação e serialização
    ├── human_attendance.test.js      ciclo do atendimento humano
    ├── bot.test.js                   handlers, deduplicação e reações
    ├── knowledge_sync_monitor.test.js polling e concorrência da base
    └── pm2_config.test.js            processo persistente

python/
├── responder.py                     orquestrador do BenefitsEngine
├── server.py                        API Python permanente e POST /reset
├── cli_respond.py                   interface usada pelo Python Bridge
├── core/
│   ├── context_engine.py            detecção de continuação
│   ├── ranking_engine.py            ranking híbrido
│   └── confidence_engine.py         decisão de confiança
├── models/
│   └── conversation_state.py        ConversationContext schema v2
├── services/
│   ├── conversation_store.py        persistência, migração e retenção
│   ├── vector_service.py            ChromaDB e busca global
│   ├── lexical_search.py             recuperação BM25 oficial
│   ├── semantic_cache.py             cache por assinatura de ranking
│   ├── metrics_service.py            JSONL e snapshot Prometheus
│   ├── index_manifest.py             fingerprint por ambiente
│   ├── google_sheets_sync.py         download, hash, lock e publicação segura
│   ├── supervised_learning.py        descoberta e aprovação de FAQ
│   ├── feature_flags.py              ativação centralizada
│   ├── knowledge_service.py         acesso à base oficial
│   ├── learning_service.py          captura sem treino automático
│   └── logging_service.py           logs das decisões
└── ai/
    ├── conversation_understanding.py planejamento e relações semânticas
    ├── openai_selector.py            reranker restrito
    └── generative_layer.py           humanização fundamentada

python/diagnostics.py                 diagnóstico de inicialização
python/google_sheets_sync.py          execução interna de uma verificação
python/manage_faq_suggestions.py      revisão governada de conhecimento

tests/
├── test_conversation_memory.py      TTL, virada do dia, RRF e retenção
├── test_conversation_understanding.py planejamento anterior ao RAG
├── test_health_transition.py         política semântica e negações
├── test_greeting_buffer.py           saudações e menu atual
├── test_human_handoff.py            reset do transbordo
├── test_openai_selection.py         seleção e falhas da API
├── test_humanization.py             grounding e fallback oficial
├── test_enterprise_features.py      shadow, cache, BM25 e governança
├── test_google_sheets_sync.py       delta, hash, falha e versão inválida
├── test_precision.py                meta de precisão
└── test_regression.py               proteção contra regressões
```

## Configuração central

As principais seções de `config/settings.json` são:

| Seção | Responsabilidade |
|---|---|
| `message_buffer` | janela e tamanho do buffer |
| `whatsapp` | timeout e reconexão |
| `python_bridge` | processos, fila e timeout |
| `health_monitor` | frequência e recuperação |
| `conversation` | TTL, contexto, RRF e retenção |
| `human_handoff` | comandos e reação de conclusão |
| `human_attendance` | encerramento automático |
| `business_hours` | expediente e fila noturna |
| `ranking` | pesos e limiares |
| `vector_search` | ChromaDB e embeddings |
| `hybrid_search` | BM25 e parâmetros da RRF |
| `feature_flags` | ativação independente dos recursos |
| `semantic_cache` | TTL e segurança da reutilização semântica |
| `observability` | métricas JSONL/Prometheus |
| `supervised_learning` | janela e frequência para novas FAQs |
| `startup_diagnostics` | política do preflight |
| `google_sheets` | fonte oficial, polling, timeout, lock e limites |
| `openai` | reranker, humanização e cache |
| `temporary_health_transition` | política temporária, exclusão e confiança |
| `fallback` | mensagem de transbordo |
| `logging` | arquivos e nível de log |

Antes de alterar pesos, modelos ou limiares em produção, execute a suíte de
precisão, regressão e estabilidade.
