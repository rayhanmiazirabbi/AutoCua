"""The names in .env that hold model providers' keys. Imports nothing, so that the desktop app can read it at once."""

PROVIDER_ENV_VARS = {
    "anthropic": "ANTHROPIC_API_KEY",
    "cerebras": "CEREBRAS_API_KEY",
    "google": "GOOGLE_API_KEY",
    "groq": "GROQ_API_KEY",
    "hcompany": "HCOMPANY_API_KEY",
    "openai": "OPENAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "perplexity": "PERPLEXITY_API_KEY",
    "requesty": "REQUESTY_API_KEY",
    "together": "TOGETHER_API_KEY",
    "aws": "AWS_API_KEY",
    "ollama": "OLLAMA_HOST",
}

OPTIONAL_ENV_VARS = [
    "AWS_BEDROCK_REGION",
    "VERTEX_PROJECT_ID",
    "VERTEX_LOCATION",
    "OLLAMA_API_KEY",
    "SPECSTREAM_API_KEY",
    "SOFYA_API_KEY",
    "TELEGRAM_BOT_TOKEN",
    "IOS_BUNDLE_ID_PREFIX",
]
