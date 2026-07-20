"""
config.py
---------
Ponto de acesso conveniente à configuração centralizada do projeto
(config/settings.json). Este arquivo existe por compatibilidade com a
estrutura solicitada na especificação — toda a lógica real de carregamento
vive em python/utils/config_loader.py (ConfigLoader), que é a fonte única de
verdade e também é usada pelos módulos internos (core/, services/ etc.).

Uso:
    from python.config import settings
    settings.get("ranking.min_confidence_to_answer")
"""
from python.utils.config_loader import get_config

settings = get_config()
