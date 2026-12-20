-- Modèles d'image OpenAI actuels (documentation du fournisseur, décembre 2026) :
-- « flare » pour itérer vite, « sunburst » pour le détail.
INSERT INTO ai_models (kind, usage, model, label, position) VALUES
    ('openai', 'image', 'gpt-image-2.6-flare', 'GPT Image 2.6 Flare (rapide)', 20),
    ('openai', 'image', 'gpt-image-2.6-sunburst', 'GPT Image 2.6 Sunburst (détaillé)', 30)
ON CONFLICT (kind, usage, model) DO NOTHING;
