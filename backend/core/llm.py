import os
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI
from dotenv import load_dotenv

load_dotenv(".env")
def get_engine(provider = "freellm"):
    if provider == "ollama":
        return ChatOllama(
            model=os.getenv("ENGINE_MODEL", "qwen2.5:3b"),
            temperature=0.7,
    )
    if provider == "freellm":
        return ChatOpenAI(
            base_url = os.getenv("FREELLM_BASE_URL"),
            api_key = os.getenv("FREELLM_API_KEY"),
            model = "auto"
        )

def get_observer(provider = "freellm"):
    if provider == "ollama":
        return ChatOllama(
            model=os.getenv("OBSERVER_MODEL", "qwen2.5:3b"),
            temperature=0.7,
        )
    if provider == "freellm":
            return ChatOpenAI(
                base_url = os.getenv("FREELLM_BASE_URL"),
                api_key = os.getenv("FREELLM_API_KEY"),
                model = "auto"
            )

def get_evaluator(provider = "freellm"):
    if provider == "ollama":
        return ChatOllama(
            model=os.getenv("EVALUATOR_MODEL", "qwen2.5:3b"),
            temperature=0.0
        )
    if provider == "freellm":
            return ChatOpenAI(
                base_url = os.getenv("FREELLM_BASE_URL"),
                api_key = os.getenv("FREELLM_API_KEY"),
                model = "auto"
            )

if __name__ == "__main__":
    pass