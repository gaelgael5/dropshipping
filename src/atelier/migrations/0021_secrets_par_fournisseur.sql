-- Une catégorie de secrets par type de fournisseur d'IA (demande de Gael du
-- 20 décembre 2026) : la clef de chaque fournisseur se range sous son nom.
INSERT INTO secret_categories (slug, label, description, position) VALUES
    ('gemini', 'Google Gemini', 'Clefs d''API Google AI Studio (Gemini).', 11),
    ('openai', 'OpenAI', 'Clefs d''API de la plateforme OpenAI.', 12),
    ('deepseek', 'DeepSeek', 'Clefs d''API de la plateforme DeepSeek.', 13)
ON CONFLICT (slug) DO NOTHING;

-- Les deux fournisseurs créés d'office pointaient vers « ia/… ». On ne les déplace
-- que si leur clef n'a PAS encore été enregistrée : une clef déjà posée reste où elle
-- est, et le fournisseur continue de la trouver (aucune configuration cassée).
UPDATE ai_providers p SET secret_ref = 'gemini/api_key'
 WHERE p.secret_ref = 'ia/gemini_api_key'
   AND NOT EXISTS (SELECT 1 FROM secrets s JOIN secret_categories c ON c.id = s.category_id
                    WHERE c.slug = 'ia' AND s.name = 'gemini_api_key');
UPDATE ai_providers p SET secret_ref = 'openai/api_key'
 WHERE p.secret_ref = 'ia/openai_api_key'
   AND NOT EXISTS (SELECT 1 FROM secrets s JOIN secret_categories c ON c.id = s.category_id
                    WHERE c.slug = 'ia' AND s.name = 'openai_api_key');
