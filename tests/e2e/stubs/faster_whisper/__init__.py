"""BOUCHON de test : remplace Whisper quand le modele n'est pas telechargeable.
Ne transcrit rien (has_speech toujours faux). Ne jamais utiliser en demonstration."""
class _Info:
    language = ""
    language_probability = 0.0

class WhisperModel:
    def __init__(self, *a, **kw): pass
    def transcribe(self, *a, **kw): return iter(()), _Info()
