-- Catalogue des modèles d'IA (demande de Gael du 20 décembre 2026) : la fenêtre d'un
-- fournisseur choisit son modèle texte et son modèle image dans cette liste, qui se
-- règle sur un écran dédié, au lieu d'un nom tapé à la main (faute de frappe = panne
-- découverte au premier appel).
CREATE TABLE ai_models (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind         text NOT NULL CHECK (kind IN ('openai', 'gemini', 'deepseek')),
    usage        text NOT NULL CHECK (usage IN ('texte', 'image')),
    model        text NOT NULL CHECK (model ~ '^[A-Za-z0-9._-]{1,100}$'),
    label        text,
    -- Pour un modèle texte : lit-il les images ? La complétion de la fiche envoie les
    -- photos modèles ; un modèle qui ne les lit pas les ignorera.
    reads_images boolean NOT NULL DEFAULT false,
    position     integer NOT NULL DEFAULT 0,
    created_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (kind, usage, model),
    -- DeepSeek ne génère pas d'images : aucun modèle image pour ce type.
    CHECK (NOT (kind = 'deepseek' AND usage = 'image'))
);

INSERT INTO ai_models (kind, usage, model, label, reads_images, position) VALUES
    ('gemini', 'texte', 'gemini-3.6-flash', 'Gemini 3.6 Flash', true, 10),
    ('gemini', 'image', 'gemini-nano-banana-2.1', 'Nano Banana 2.1', false, 10),
    ('openai', 'texte', 'gpt-5-mini', 'GPT-5 mini', true, 10),
    ('openai', 'image', 'gpt-image-1.5', 'GPT Image 1.5', false, 10),
    ('deepseek', 'texte', 'deepseek-flash', 'DeepSeek Flash (lit les images)', true, 10),
    ('deepseek', 'texte', 'deepseek-v4-pro', 'DeepSeek V4 Pro (texte seul)', false, 20);

-- Les modèles déjà réglés sur un fournisseur entrent au catalogue : aucune
-- configuration existante ne devient invalide.
INSERT INTO ai_models (kind, usage, model, label)
SELECT DISTINCT kind, 'texte', text_model, text_model FROM ai_providers
ON CONFLICT (kind, usage, model) DO NOTHING;
INSERT INTO ai_models (kind, usage, model, label)
SELECT DISTINCT kind, 'image', image_model, image_model FROM ai_providers
 WHERE image_model IS NOT NULL
ON CONFLICT (kind, usage, model) DO NOTHING;
