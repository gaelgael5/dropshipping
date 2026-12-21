-- Genre « neutre » (demande de Gael du 21 décembre 2026) : pas de mannequin, l'article
-- est photographié seul (posé par terre, à plat…). Un « mannequin » neutre est une mise
-- en scène sans personne (sol, table, drap) ; il a son propre défaut.
ALTER TABLE reference_photos DROP CONSTRAINT reference_photos_gender_check;
ALTER TABLE reference_photos
    ADD CONSTRAINT reference_photos_gender_check CHECK (gender IN ('femme', 'homme', 'neutre'));
ALTER TABLE mannequin_templates DROP CONSTRAINT mannequin_templates_gender_check;
ALTER TABLE mannequin_templates
    ADD CONSTRAINT mannequin_templates_gender_check CHECK (gender IN ('femme', 'homme', 'neutre'));
ALTER TABLE candidates DROP CONSTRAINT candidates_gender_check;
ALTER TABLE candidates
    ADD CONSTRAINT candidates_gender_check CHECK (gender IN ('femme', 'homme', 'mixte', 'neutre'));
