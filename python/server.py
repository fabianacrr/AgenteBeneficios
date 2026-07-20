# python/server.py
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from python.responder import get_engine

app = FastAPI(title="Benefits Engine API")

# Inicializa o motor de busca na memória UMA ÚNICA VEZ ao subir o servidor
engine = get_engine()

class QueryRequest(BaseModel):
    user_id: str
    message: str

@app.post("/ask")
async def ask_benefits_engine(payload: QueryRequest):
    try:
        # Processa a resposta utilizando o pipeline idêntico ao do CLI
        response = engine.process(user_id=payload.user_id, raw_text=payload.message)
        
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
            "processing_ms": response.processing_ms
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

if __name__ == "__main__":
    import uvicorn
    # Roda o servidor local na porta 8000
    uvicorn.run(app, host="127.0.0.1", port=8000)
