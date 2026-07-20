import pandas as pd
import json
from datetime import datetime
import os

def atualizar_base_conhecimento():
    # 1. Caminho dos arquivos (Ajustado para ler a planilha da raiz ou da pasta data)
    planilha_path = "planilha_beneficios.xlsx"
    if not os.path.exists(planilha_path):
        planilha_path = "data/planilha_beneficios.xlsx" # Tenta na pasta data caso não esteja na raiz
        
    json_path = "data/base_conhecimento.json"
    
    if not os.path.exists(planilha_path):
        print(f"❌ Erro: A planilha '{planilha_path}' não foi encontrada.")
        return

    print(f"🔄 Lendo a planilha '{planilha_path}'...")
    
    # 2. Carrega a planilha Excel
    df = pd.read_excel(planilha_path)
    
    items = []
    
    # 3. Mapeia as colunas em português para gerar o JSON em inglês idêntico ao seu original
    for index, row in df.iterrows():
        # Tratamento das palavras-chave separadas por vírgula no Excel
        palavras_raw = str(row.get('palavras_chave', ''))
        keywords_list = [p.strip().lower() for p in palavras_raw.split(',') if p.strip()]
        
        item = {
            "code": str(row.get('codigo', f"VA{index+1:03d}")),
            "question": str(row.get('pergunta', '')),
            "answer": str(row.get('resposta', '')),
            "category": str(row.get('categoria', 'vale_alimentacao')),
            "keywords": keywords_list,
            "intent_id": str(row.get('intent_id', 'consultar_data_pagamento')),
            "row_number": index + 2  # Conta a linha correta do Excel (+2 por causa do cabeçalho)
        }
        items.append(item)
    
    # 4. Estrutura final com os metadados corretos
    dados_finais = {
        "generated_at": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.%f") + "+00:00",
        "source_spreadsheet": os.path.basename(planilha_path),
        "total_items": len(items),
        "items": items
    }
    
    # 5. Salva ou sobrescreve o arquivo JSON
    with open(json_path, 'w', encoding='utf-8') as f:
        json.dump(dados_finais, f, ensure_ascii=False, indent=2)
        
    print(f"✅ Sucesso! O arquivo '{json_path}' foi atualizado com {len(items)} itens.")

if __name__ == "__main__":
    atualizar_base_conhecimento()