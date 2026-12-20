-- Comptes de l'interface, connectés par le fournisseur d'identité (OIDC) de la maison.
-- Décision de Gael du 20 décembre 2026 : l'atelier est exposé sur Internet, toute
-- l'interface passe derrière une connexion ; gérant et freelances.

CREATE TABLE accounts (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    -- Ancrage sur le couple (émetteur, sujet), jamais sur l'email : l'email change chez
    -- le fournisseur, et un « sub » n'est unique que chez son émetteur (standard OIDC
    -- maison, §3). Changer de fournisseur ne doit pas confondre deux personnes.
    issuer         text NOT NULL,
    subject        text NOT NULL,
    email          text,
    email_verified boolean NOT NULL DEFAULT false,
    display_name   text,
    -- Rôles en base locale, jamais lus dans le jeton (standard OIDC maison, §1 et §9) :
    -- le royaume est partagé avec d'autres projets, un compte valide chez le
    -- fournisseur ne donne aucun droit ici. Tout nouveau compte arrive « en_attente ».
    role           text NOT NULL DEFAULT 'en_attente'
                   CHECK (role IN ('gerant', 'freelance', 'en_attente', 'refuse')),
    -- Un freelance est relié à SON capteur : c'est ce qui borne ce qu'il voit (son jeton,
    -- ses pages). Un capteur n'a qu'un compte.
    capturer_id    bigint UNIQUE REFERENCES capturers (id) ON DELETE RESTRICT,
    created_at     timestamptz NOT NULL DEFAULT now(),
    last_login_at  timestamptz,
    decided_at     timestamptz,
    UNIQUE (issuer, subject),
    CHECK (role <> 'freelance' OR capturer_id IS NOT NULL)
);

-- Sessions côté serveur : la base ne garde que l'empreinte du jeton (une sauvegarde
-- qui circule ne permet pas d'endosser une session), et retirer un compte coupe toutes
-- ses sessions par cascade.
CREATE TABLE sessions (
    token_hash  bytea PRIMARY KEY,
    account_id  bigint NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL
);
CREATE INDEX sessions_account_idx ON sessions (account_id);

-- Connexions en cours (entre le départ vers le fournisseur et le retour) : « state »
-- (empreinte), « nonce » et vérificateur PKCE. Usage unique, durée courte.
CREATE TABLE login_requests (
    state_hash    bytea PRIMARY KEY,
    nonce         text NOT NULL,
    code_verifier text NOT NULL,
    return_to     text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now()
);
