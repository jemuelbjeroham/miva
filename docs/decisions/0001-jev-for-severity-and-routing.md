# ADR 0001: Jev for severity and routing
Status: accepted
Severity and routing are classification problems that need fast, calibrated, typed outputs. Jev (TypeSafe)
returns a Choice with confidence in one pass. Below `JEV_MIN_CONFIDENCE` we fall back to Gemini reasoning,
then to a human. Gemini remains the core for voice, planning, execution and learning.
