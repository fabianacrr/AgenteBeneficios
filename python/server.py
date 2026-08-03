# python/server.py
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from python.responder import BenefitsEngine

app = FastAPI(title="Benefits Engine API")

# Inicializa o motor de busca na memória UMA ÚNICA VEZ ao subir o servidor
engine = BenefitsEngine(persist_conversations=True)

class QueryRequest(BaseModel):
    user_id: str
    message: str
    correlation_id: str | None = None


class ResetRequest(BaseModel):
    user_id: str

@app.post("/ask")
async def ask_benefits_engine(payload: QueryRequest):
    try:
        # Processa a resposta utilizando o pipeline idêntico ao do CLI
        response = engine.process(
            user_id=payload.user_id,
            raw_text=payload.message,
            correlation_id=payload.correlation_id,
        )
        
        # Converte a EngineResponse para um dicionário compatível com JSON
        return {
            "text": response.text,
            "matched": response.matched,
            "confidence": response.confidence,
            "category": response.category,
            "intent_id": response.intent_id,
            "fallback": getattr(response, "fallback", False),
            "urgent": getattr(response, "urgent", False),
            "domain_valid": getattr(response, "domain_valid", True),
            "suppress_response": getattr(response, "suppress_response", False),
            "processing_ms": response.processing_ms,
            "correlation_id": response.correlation_id,
            "decision_source": response.decision_source,
            "cache_hit": response.cache_hit,
            "semantic_cache_hit": response.semantic_cache_hit,
            "shadow_selected_code": response.shadow_selected_code,
            "shadow_agreement": response.shadow_agreement,
            "metrics": response.metrics,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/reset")
async def reset_conversation(payload: ResetRequest):
    """Limpa a memória curta do Python; o Node continua dono do handoff."""
    try:
        context = engine.reset_context(payload.user_id)
        return {
            "reset": True,
            "user_id": payload.user_id,
            "status": context.status.value,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

if __name__ == "__main__":
    import uvicorn
    # Roda o servidor local na porta 8000
    uvicorn.run(app, host="127.0.0.1", port=8000)
