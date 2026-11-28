@echo off
rem Start the local Anthropic->OpenAI translator (127.0.0.1:4010). Keep this window open while using cc-free.bat.
set NO_PROXY=127.0.0.1,localhost
python "%~dp0gateway.py" --port 4010
