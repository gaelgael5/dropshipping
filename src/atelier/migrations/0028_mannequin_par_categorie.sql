-- Choix du mannequin par la catégorie (décision de Gael, 23 décembre 2026) : l'IA
-- catégorise l'article, l'atelier en déduit le profil de mannequin et le mode de photo
-- (profil personne = porté, mise en scène neutre = posé). UN SEUL profil par catégorie
-- (clé primaire) : une sous-catégorie plus précise peut porter le sien, le choix part de
-- la catégorie la plus précise et remonte vers ses parents.
CREATE TABLE mannequin_template_categories (
    category_id bigint PRIMARY KEY REFERENCES categories (id) ON DELETE CASCADE,
    template_id bigint NOT NULL REFERENCES mannequin_templates (id) ON DELETE CASCADE
);

CREATE INDEX mannequin_template_categories_template_idx
    ON mannequin_template_categories (template_id);

-- Automatisation des étapes, cochée par Gael (une seule ligne). Valeurs par défaut =
-- comportement d'avant : complétion IA automatique, photo portée lancée à la main.
CREATE TABLE automation_settings (
    id              smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    auto_completion boolean NOT NULL DEFAULT true,
    auto_photo      boolean NOT NULL DEFAULT false,
    updated_at      timestamptz NOT NULL DEFAULT now()
);

INSERT INTO automation_settings (id) VALUES (1);
