# AgenteBeneficios

Plataforma corporativa de atendimento inteligente para dúvidas sobre
benefícios (Vale-Alimentação, Vale-Transporte, Plano de Saúde, Plano
Odontológico, Seguro de Vida e RH), via WhatsApp. O motor é um **mecanismo de
recuperação de conhecimento** (Knowledge Retrieval Engine) — não um conjunto
de `if/else` — construído automaticamente a partir de uma planilha, com
compreensão de linguagem natural, sinônimos, intenções, contexto de conversa
e busca semântica (RAG). A OpenAI atua somente como classificador opcional
entre os cinco documentos recuperados; ela nunca redige a resposta.

## Resultado atual

Rodando `python run_tests.py` neste projeto: **20/20 testes passando**,
incluindo o benchmark de precisão (`benchmark/benchmark_questions.json`),
que hoje está em **97,4% de acerto** (37/38 perguntas) sobre a base de
exemplo com 17 perguntas cadastradas.

## Visão geral da arquitetura

```
WhatsApp
  │
  ▼
Baileys (node/bot.js + login_wpp.js)
  │
  ▼
Gerenciador de Conversa (node/conversation_manager.js)
  │
  ▼
Message Buffer (node/message_buffer.js)  ── junta mensagens quebradas
  │
  ▼
Ponte Python (node/python_bridge.js → python/cli_respond.py)
  │
  ▼
Motor Inteligente (python/responder.py = BenefitsEngine)
  │   Normalização → Tokenização → Correção ortográfica → Sinônimos
  │   → Intenção → Entidades → Domínio → Categoria → Contexto
  │   → ChromaDB (Top 5) → Ranking multi-camada
  │   → OpenAI opcional (somente em ambiguidades) → Resposta/Fallback
  │   → Logs + Aprendizado
  ▼
Resposta → WhatsApp
```

### Por que não é "só um chatbot"

- **Zero regras fixas por pergunta.** Toda pergunta nova é adicionada
  **apenas** editando a planilha (`data/planilha_beneficios.xlsx`) e rodando
  `python python/sync_base.py`. Nenhum código-fonte precisa mudar.
- **Sinônimos, intenções, domínio, categorias, stopwords, saudações e
  entidades** são todos arquivos JSON em `knowledge/`, versionáveis e
  editáveis sem tocar em Python.
- **Índices invertidos** (`knowledge_service.py`) garantem que a busca não
  faça varredura completa da base — o sistema foi desenhado para escalar de
  100 para 50.000 perguntas sem alteração de código.
- **Busca vetorial (RAG)** com ChromaDB, e fallback automático para um
  backend TF-IDF interno caso o ambiente não tenha acesso ao download do
  modelo de embedding do ChromaDB (útil em redes restritas/CI).
- **OpenAI sem geração de respostas.** O schema da chamada permite apenas um
  dos códigos do Top 5 ou `MATCH_REJEITADO`. O texto devolvido ao colaborador
  é sempre lido de `base_conhecimento.json`, sem reescrita.
- **Fallback automático.** Chave ausente, integração desligada, erro de API,
  indisponibilidade ou timeout mantêm a decisão local do RAG sem exceção.

## Estrutura de pastas

```
AgenteBeneficios/
├── config/settings.json        # TODA a configuração do sistema (sem valores fixos no código)
├── knowledge/                  # Base de conhecimento "estrutural": sinônimos, intenções, domínio...
├── data/
│   ├── planilha_beneficios.xlsx    # Fonte da verdade das perguntas/respostas
│   ├── base_conhecimento.json      # Gerado por sync_base.py — nunca editar à mão
│   ├── chroma_store/                # Índice vetorial (ChromaDB)
│   └── conversations/               # Estado de conversa persistido (usado pela ponte Node↔Python)
├── python/
│   ├── core/        # Módulos de NLU/ranking, cada um com responsabilidade única
│   ├── services/     # Orquestração de I/O: knowledge, vector, sync, logging, learning
│   ├── validators/   # Validação da planilha
│   ├── models/        # Dataclasses (Question, Answer, ConversationState)
│   ├── ai/            # Seletor OpenAI restrito aos candidatos recuperados
│   ├── responder.py    # Orquestrador central (o "cérebro")
│   ├── sync_base.py    # CLI: sincroniza planilha → base + vetores + relatório
│   ├── build_vector.py # CLI: reconstrói só o índice vetorial
│   ├── rag.py           # CLI: busca semântica isolada
│   └── cli_respond.py   # Ponte usada pelo Node.js (uma pergunta por chamada)
├── node/
│   ├── bot.js                  # Entrypoint: conecta ao WhatsApp e liga tudo
│   ├── login_wpp.js            # Autenticação Baileys (QR Code, sessão)
│   ├── message_buffer.js       # Junta mensagens consecutivas
│   ├── conversation_manager.js # Espelho leve de estado de conversa no Node
│   ├── python_bridge.js        # Chama python/cli_respond.py
│   └── tests/message_buffer.test.js
├── tests/               # pytest: precisão, regressão, integração, performance
├── benchmark/           # Conjunto de perguntas + runner de precisão
├── learning/            # Perguntas não encontradas, fila de revisão, aprovadas
├── logs/                # Decisões do motor, erros, relatórios
└── run_tests.py         # `python run_tests.py` — roda toda a suíte
```

## Como rodar

### Configurar a OpenAI

Instale as dependências e crie o `.env` na raiz (pode copiar
`.env.example`):

```bash
pip install -r python/requirements.txt
cp .env.example .env
```

Informe apenas a chave no `.env`:

```env
OPENAI_API_KEY=xxxxxxxxxxxxxxxx
```

O arquivo já está protegido pelo `.gitignore`. Para ativar, desativar ou
trocar o modelo, edite `config/settings.json`:

```json
{
  "openai": {
    "enabled": true,
    "model": "gpt-4o-mini"
  }
}
```

- Ativar: `enabled: true` e uma chave válida no `.env`.
- Desativar: `enabled: false`. O RAG continua funcionando normalmente.
- Trocar o modelo: altere somente `model` para outro modelo compatível com
  Structured Outputs.
- Sem chave: não há chamada à API e não há erro; o RAG decide sozinho.

O modelo `gpt-4o-mini` suporta Structured Outputs e é adequado a tarefas
focadas de classificação. Consulte a
[documentação oficial do modelo](https://developers.openai.com/api/docs/models/gpt-4o-mini).

### 1. Motor Python (núcleo do sistema)

```bash
cd AgenteBeneficios
pip install -r python/requirements.txt

# Sempre que a planilha (data/planilha_beneficios.xlsx) mudar:
python python/sync_base.py

# Rodar a suíte completa de testes (precisão, regressão, integração, performance):
python run_tests.py

# Rodar só o benchmark de precisão com relatório detalhado:
python benchmark/run_benchmark.py

# Testar uma pergunta isolada pela linha de comando:
python python/cli_respond.py "usuario_teste" "Quando cai o Vale Alimentação?"
```

### 2. Bot do WhatsApp (Node.js + Baileys)

```bash
cd AgenteBeneficios/node
npm install
npm test          # testes do message buffer, sem precisar conectar ao WhatsApp
node bot.js        # inicia o bot — escaneie o QR Code exibido no terminal
```

Na primeira conexão, um QR Code aparece no terminal. Escaneie em
**WhatsApp → Aparelhos conectados → Conectar um aparelho**. A sessão fica
salva em `node/.auth_session/` (não versionar este diretório).

> O Node chama `python/cli_respond.py` como subprocesso a cada mensagem
> (uma chamada Python por pergunta). O contexto da conversa é persistido em
> `data/conversations/*.json` entre as chamadas. Essa é a abordagem mais
> simples que atende ao fluxo pedido; para volumes muito altos de mensagens,
> o mesmo `cli_respond.py` pode futuramente rodar atrás de um pequeno
> servidor HTTP em Python, sem precisar alterar o motor.

## Editando a base de conhecimento

A única fonte de perguntas/respostas é `data/planilha_beneficios.xlsx`, com
as colunas:

| coluna | obrigatório | descrição |
|---|---|---|
| `codigo` | sim | identificador único (ex.: `VA001`) |
| `categoria` | sim | uma das categorias em `knowledge/categories.json` |
| `pergunta` | sim | pergunta "canônica" (não precisa cobrir todas as variações — sinônimos cuidam disso) |
| `resposta` | sim | resposta final enviada ao usuário |
| `palavras_chave` | não | termos separados por vírgula, reforçam a busca |
| `intent_id` | não | associa a linha a uma intenção de `knowledge/intents.json` |

Após editar, rode `python python/sync_base.py`. Ele:

1. Lê a planilha.
2. Valida (duplicatas, respostas vazias, categorias inexistentes, códigos
   repetidos, perguntas conflitantes, perguntas muito parecidas, etc.) e
   gera um relatório completo (`logs/relatorio_sincronizacao.json`).
3. Reconstrói `data/base_conhecimento.json`.
4. Reconstrói o índice vetorial.
   A quantidade de documentos no ChromaDB é sincronizada com a base; registros
   removidos não permanecem como vetores órfãos.
5. Linhas com **erro** são excluídas da base (mas reportadas); linhas com
   **aviso** entram na base normalmente.

O comando legado `python python/update_knowledge.py` usa exatamente o mesmo
pipeline. Cabeçalhos em português ou inglês (`codigo`/`code`,
`palavras_chave`/`keywords`, `intent_id`/`intent`) são aceitos. Células vazias
permanecem nulas, nunca viram a string `"nan"`. Quando uma intenção estiver
vazia, ela só é inferida se houver conceito específico, confiança suficiente e
categoria compatível; intenções declaradas na planilha sempre têm prioridade.

Depois de sincronizar, rode `python run_tests.py` — o teste de regressão
(`tests/test_regression.py`) detecta automaticamente se a mudança fez
alguma pergunta que antes funcionava passar a falhar.

## Ranking e controle de custo

O match exato é determinístico, recebe score 100 e nunca chama a OpenAI. Nos
matches aproximados, os pesos somam 100:

| sinal | peso | papel |
|---|---:|---|
| similaridade vetorial (embedding) | 55 | critério principal |
| intenção/exemplos cadastrados | 14 | apoio contextual |
| conceitos e sinônimos | 10 | apoio semântico de domínio |
| categoria | 7 | desempate de benefício |
| contexto da conversa | 5 | continuidade do assunto |
| palavras-chave | 9 | apoio lexical, nunca critério principal |

O roteador pontua a frase completa: expressões específicas e sinais de contexto
(`vale transporte`, `ônibus`, `passagem`) valem mais que termos isolados e
ambíguos (`vale`, `cartão`, `plano`). Sem margem segura, nenhuma categoria é
imposta e a recuperação vetorial permanece global. Um resultado de outra
categoria só é respondido localmente com confiança mínima de `0.65`; abaixo
disso ele segue para OpenAI/fallback humano.

A OpenAI não é chamada em match exato nem quando a confiança é pelo menos
`0.90` e a vantagem sobre o segundo colocado é pelo menos `0.15`. Nos casos
ambíguos, recebe apenas a pergunta e metadados dos cinco candidatos (código,
pergunta oficial e categoria). A resposta oficial não é enviada nem gerada.

Decisões são armazenadas por cinco minutos em SQLite, usando uma chave
derivada de usuário + pergunta normalizada + candidatos + modelo. Isso evita
nova chamada para a mesma dúvida do mesmo usuário e funciona mesmo com o
Python sendo iniciado como subprocesso pelo Node.

## Ajustando comportamento sem tocar em código

Tudo isso é editável em `config/settings.json`:

- Tempo de espera do Message Buffer, tamanho máximo do buffer.
- Pesos de cada camada do ranking (exato, sinônimo, intenção, semântico,
  categoria, contexto, palavra-chave) e o "normalizador" de confiança.
- Limiar mínimo de confiança para responder.
- Minutos de inatividade até reiniciar a conversa.
- Mensagem de fallback e de boas-vindas (a de boas-vindas fica em
  `knowledge/greetings.json`).
- Ligar/desligar o classificador (`openai.enabled`), trocar o modelo e ajustar
  timeout, cache e limiares de alta confiança.
- Trocar o backend de busca vetorial (`vector_search.backend`).

Sinônimos, termos de domínio, intenções, categorias, stopwords, saudações,
entidades e padrões de contexto ficam todos em `knowledge/*.json`.

## Aprendizado contínuo

Toda pergunta que cai em fallback é registrada em
`learning/perguntas_nao_encontradas.json`, junto com os 3 candidatos mais
próximos que o motor considerou (útil para decidir se falta uma linha na
planilha ou um sinônimo). `learning/fila_revisao.json` e
`learning/perguntas_aprovadas.json` já estão preparados para o fluxo de um
analista revisar e aprovar novas entradas antes de irem para a planilha.

## Como interpretar os logs

Cada decisão gera uma linha estruturada em `logs/decisoes.jsonl` e um resumo
legível em `logs/motor_decisoes.log`. Os principais campos são:

| campo | significado |
|---|---|
| `query` | pergunta recebida |
| `top_5_candidates` | códigos, perguntas, scores e similaridade vetorial |
| `top_candidate_code` | candidato efetivamente escolhido |
| `routing_category` | categoria escolhida pelo contexto amplo, ou nula se ambígua |
| `category_scores` | evidências ponderadas para todas as categorias detectadas |
| `decision_status` | `MATCH_EXATO`, `MATCH_APROXIMADO` ou `MATCH_REJEITADO` |
| `decision_source` | `exact`, `rag`, `rag_high_confidence`, `openai`, `openai_cache` ou fallback da API |
| `openai_used` | houve tentativa real de chamada nessa decisão |
| `cache_hit` | a decisão veio do cache |
| `processing_ms` | tempo total do processamento |

O seletor usa timeout curto e desativa retries automáticos para não bloquear o
WhatsApp. Falhas retornam imediatamente ao ranking local. A biblioteca oficial
documenta a configuração de timeouts, retries e exceções no
[repositório openai-python](https://github.com/openai/openai-python#handling-errors).

## Comandos operacionais

```bash
# Sincronizar Google Sheets/planilha local para a base e o ChromaDB
python python/sync_base.py

# Alias compatível: também sincroniza JSON + ChromaDB + metadados
python python/update_knowledge.py

# Reconstruir apenas o índice vetorial
python python/build_vector.py

# Executar todos os testes Python
python run_tests.py

# Executar o benchmark de precisão
python benchmark/run_benchmark.py

# Testar o motor pela CLI
python python/cli_respond.py "usuario_teste" "Quando cai o Vale Alimentação?"

# Iniciar o chatbot
cd node
npm install
npm test
node bot.js
```

## Próximos passos sugeridos (fora do escopo desta entrega)

- Servir `cli_respond.py` atrás de um processo Python de longa duração (HTTP
  ou fila) para eliminar o overhead de iniciar um processo Python por
  mensagem em cenários de alto volume.
- Persistir logs também em MySQL (estrutura já prevista em
  `config/settings.json → mysql`, hoje desligada).
