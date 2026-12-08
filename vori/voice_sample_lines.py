"""The lines Settings > Voice speaks when you preview a voice.

Plain data, written to be edited: change a sentence, add one, drop one. Keep
each to a single sentence of about four seconds spoken at most — the clip is
generated whole and sent to the page, so a longer line is a slower first play
and a bigger download. Plays rotate through a voice's list in order, so
consecutive previews of the same voice always differ. A voice with no entry
(or an empty list) falls back to DEFAULT_LINES.
"""

DEFAULT_LINES = [
    "Welcome to the Ginu club.",
    "How's the work going today?",
    "Whenever you're ready, I'm listening.",
    "Tell me what we're building next.",
]

LINES: dict[str, list[str]] = {
    # af_heart — the default; warm and unhurried
    "af_heart": [
        "Welcome to the Ginu club.",
        "How's the work going today?",
        "I'm glad you're here — what shall we make?",
        "Take your time, I'm not going anywhere.",
    ],
    # af_bella — bright, a little theatrical
    "af_bella": [
        "Oh, hello! Shall we get something done?",
        "Big ideas welcome — Ginu is all ears.",
        "I've been looking forward to this conversation.",
        "Let's make today's list a short one.",
    ],
    # af_nicole — soft, close, calm
    "af_nicole": [
        "Easy does it — we have all the time we need.",
        "Whenever you're ready, just say it out loud.",
        "No rush at all. I'll keep your place.",
        "Here's to a quiet, productive stretch of work.",
    ],
    # af_sarah — clear and friendly
    "af_sarah": [
        "Hi, it's Ginu. What are we working on?",
        "Good to hear from you — how's your day?",
        "Pick a task, any task, and I'll help.",
        "Say the word and I'll get started.",
    ],
    # af_sky — light and quick
    "af_sky": [
        "Right then, what's first on the list?",
        "Fresh start, fresh ideas — go on.",
        "Quick question: big task or small one first?",
        "I'm ready when you are.",
    ],
    # am_adam — steady, plain-spoken
    "am_adam": [
        "Right. What needs doing?",
        "Let's get the hard part out of the way first.",
        "Welcome to the Ginu club.",
        "Tell me where to start and I'll start.",
    ],
    # am_michael — easygoing, friendly
    "am_michael": [
        "Hey there, good to have you back.",
        "How's the work going today?",
        "Let's turn that idea into something real.",
        "No pressure — just talk it through with me.",
    ],
    # bf_emma — British, polished
    "bf_emma": [
        "Good to see you — shall we begin?",
        "Do tell me what you're working on today.",
        "I'll take care of the details, you take the lead.",
        "Welcome to the Ginu club.",
    ],
    # bf_isabella — British, elegant
    "bf_isabella": [
        "What a lovely day to get things done.",
        "Shall we make something rather good together?",
        "Whatever you need, I'm quite at your service.",
        "Do carry on — I'm listening.",
    ],
    # bm_george — British, a gentleman
    "bm_george": [
        "Ah, there you are. Shall we make a start?",
        "I dare say today's work is in good hands.",
        "Welcome to the Ginu club.",
        "Take a seat, and tell me what's on your mind.",
    ],
    # bm_lewis — British, dry
    "bm_lewis": [
        "Right, let's see what trouble we can get into.",
        "Another day, another very reasonable plan.",
        "How's the work going? Be honest.",
        "I'll listen, you talk — it's a good arrangement.",
    ],
}
