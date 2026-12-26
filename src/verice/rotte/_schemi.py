"""Modelli Pydantic di richiesta condivisi fra le rotte FastAPI di Verice."""
from pydantic import BaseModel


class SceltaModello(BaseModel):
    # Tutti e tre o nessuno: nessuno = Modalità standard, sceglie il server.
    motore_tipo: str | None = None
    motore_url: str | None = None
    modello: str | None = None
    # Inattività dopo cui Ollama libera la memoria: «2m», «5m», «10m», «-1» (mai); None = default.
    keep_alive: str | None = None


class AllegatoChat(BaseModel):
    nome: str
    testo: str
    troncato: bool = False
    avvisi_copertura: list[str] = []


class ImmagineChat(BaseModel):
    nome: str
    mime: str | None = None
    contenuto_b64: str


class RichiestaChat(SceltaModello):
    conversazione: str
    testo: str = ""
    modo: str = "chat"
    selezione: list[str] | None = None
    max_token: int = 4096
    # Scelte per messaggio del vestito (es. {"modalita": "approfondita"}): passano al plugin
    # solo le chiavi e i valori dichiarati nel suo manifest (vestiti.opzioni_messaggio).
    opzioni: dict = {}
    allegati: list[AllegatoChat] = []
    # Solo Chat: immagini per i modelli vision (allegati.prepara_immagini) e ragionamento del modello.
    immagini: list[ImmagineChat] = []
    ragionamento: bool = False


class RichiestaScarica(BaseModel):
    modello: str
    motore_tipo: str | None = None      # se c'è, dev'essere «ollama»
    motore_url: str | None = None       # None = il primo Ollama trovato sulla macchina


class RichiestaMemoria(BaseModel):
    modello: str | None = None          # None = tutti quelli caricati
    motore_url: str | None = None       # None = ogni Ollama trovato sulla macchina


class RichiestaCalibrazione(BaseModel):
    modello: str | None = None          # None = tutti quelli non ancora calibrati (e gli stantii)
    motore_url: str | None = None       # None = il primo Ollama trovato sulla macchina


class RichiestaProva(BaseModel):
    modello: str
    motore_url: str | None = None       # None = il primo server che ha il modello
    dopo_download: bool = False         # se va bene, le altre prove seguono da sole a computer libero


class RichiestaProgetto(BaseModel):
    nome: str | None = None
    istruzioni: str | None = None
    cartella_locale: str | None = None


class RichiestaConversazione(BaseModel):
    # Campi assenti = invariati; «progetto_id»: null = Chat libere.
    model_config = {"extra": "forbid"}
    titolo: str | None = None
    progetto_id: str | None = None


class RichiestaLavoro(SceltaModello):
    conversazione: str
    testo: str = ""
    campi: dict = {}


class RichiestaRevisioneAmbigui(SceltaModello):
    """Rivede solo le prove rimaste «da rivedere» (AMBIGUO) di una prova di AI Pentester già salvata."""
    conversazione: str
    artefatto: str
