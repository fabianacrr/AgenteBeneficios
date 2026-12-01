# Magda · Agente de Benefícios

Assistente de WhatsApp que ajuda colaboradores a tirar dúvidas sobre **vale-alimentação e refeição, vale-transporte, plano de saúde, assistência odontológica e seguro de vida**.

**Desenvolvimento:** Fabiana Cristina Oliveira Manoel · Gestão da Informação, UFPE.

## O problema

As orientações sobre benefícios precisam chegar ao colaborador com rapidez e seguir as regras oficiais. O agente reúne essas orientações em uma base consultável e encaminha à equipe de Benefícios os casos que precisam de análise humana.

## Como funciona

1. **Recebe a pergunta.** A integração com WhatsApp agrupa mensagens consecutivas e usa o contexto recente para interpretar perguntas de continuação.
2. **Busca na base oficial.** A base é sincronizada a partir do Google Sheets. Para recuperar orientações relevantes, o motor combina busca semântica no ChromaDB e busca por termos com BM25.
3. **Responde com base na orientação encontrada.** A API da OpenAI pode ajudar a interpretar a dúvida, escolher entre os candidatos recuperados e adaptar a redação da resposta ao contexto da conversa.
4. **Encaminha os casos que precisam de análise.** Quando falta uma orientação adequada, o fluxo prevê atendimento pela equipe de Benefícios.

Essa abordagem é chamada de **RAG** (*Retrieval-Augmented Generation*). A busca fornece ao modelo as informações de referência antes de ele redigir a resposta.

## Exemplo de atendimento

> **Colaborador:** Meu vale-alimentação não caiu. O que eu faço?  
> **Agente:** Identifica o tema e procura na base a orientação para problemas de crédito. Se a situação depender da análise do cadastro do colaborador, encaminha o caso para a equipe.

## Onde olhar no código

| Parte | O que você encontra |
| --- | --- |
| [Integração com WhatsApp](node/bot.js) | Entrada das mensagens, integração Baileys e fluxo de atendimento |
| [Motor de respostas](python/responder.py) | Processamento da pergunta, recuperação de orientações e decisão de resposta |
| [Configurações](config/settings.json) | Parâmetros da busca, da integração com OpenAI e do atendimento |
| [Testes do motor](tests/) e [testes da integração](node/tests/) | Casos de contexto, recuperação, atendimento humano e estabilidade |
| [Guia técnico](DOCUMENTACAO.md) | Arquitetura, instalação, execução pela linha de comando, testes e limitações |

O [guia de testes](DOCUMENTACAO.md#testes) inclui o benchmark de recuperação e os resultados da última execução registrada na documentação. Para uma avaliação do motor sem conectar o WhatsApp, consulte a [execução pela linha de comando](DOCUMENTACAO.md#cli-do-motor-python).
