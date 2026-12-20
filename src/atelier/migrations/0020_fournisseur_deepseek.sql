-- DeepSeek comme fournisseur (demande de Gael du 20 décembre 2026). DeepSeek ne génère
-- pas d'images : son modèle image est absent (NULL), et il ne peut servir qu'à l'usage
-- « texte » (rédaction, complétion de la fiche ; deepseek-flash lit les images).
ALTER TABLE ai_providers DROP CONSTRAINT ai_providers_kind_check;
ALTER TABLE ai_providers
    ADD CONSTRAINT ai_providers_kind_check CHECK (kind IN ('openai', 'gemini', 'deepseek'));
ALTER TABLE ai_providers ALTER COLUMN image_model DROP NOT NULL;
-- Les fournisseurs qui génèrent des images gardent un modèle image obligatoire.
ALTER TABLE ai_providers
    ADD CONSTRAINT ai_providers_image_model_check2
    CHECK (kind = 'deepseek' OR image_model IS NOT NULL);
