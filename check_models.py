"""Run this to see exactly which models are live on your Groq key."""
import os, sys
from dotenv import load_dotenv
load_dotenv()

try:
    from groq import Groq
    client = Groq(api_key=os.environ["GROQ_API_KEY"])
    models = client.models.list()
    print("\nLIVE models on your Groq account:\n")
    for m in sorted(models.data, key=lambda x: x.id):
        print(f"  {m.id}")
except Exception as e:
    print(f"Error: {e}")
