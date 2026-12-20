-- Une catégorie de secrets peut être associée à UN type de fournisseur d'IA (demande de
-- Gael du 20 décembre 2026) : la fenêtre d'un fournisseur ne propose alors que les clefs
-- de cette catégorie, et une clef rangée ailleurs est refusée. Un type n'a qu'une
-- catégorie (index unique partiel) ; une catégorie sans type reste libre (plateformes…).
ALTER TABLE secret_categories ADD COLUMN provider_kind text
    CHECK (provider_kind IN ('openai', 'gemini', 'deepseek'));
CREATE UNIQUE INDEX secret_categories_one_per_provider
    ON secret_categories (provider_kind) WHERE provider_kind IS NOT NULL;
UPDATE secret_categories SET provider_kind = slug WHERE slug IN ('openai', 'gemini', 'deepseek');
