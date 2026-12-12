-- Counting real people on the website. A visitor is a random id the site keeps in the
-- browser; a page view is one page it opened, and `person` is set once someone scrolled,
-- clicked, tapped or typed on it. No IP address, name or cookie is stored. The API deletes
-- page views after 90 days, and visitors left with none.
CREATE TABLE IF NOT EXISTS visitors (
    id              UUID PRIMARY KEY,
    first_seen      TIMESTAMPTZ NOT NULL DEFAULT now(),
    first_person_at TIMESTAMPTZ,
    device          VARCHAR(10) NOT NULL CONSTRAINT ck_visitors_device CHECK (device IN ('phone', 'desktop')),
    country         VARCHAR(2),
    referrer_host   VARCHAR(100)
);

CREATE TABLE IF NOT EXISTS page_views (
    id         BIGSERIAL PRIMARY KEY,
    visitor_id UUID NOT NULL REFERENCES visitors (id) ON DELETE CASCADE,
    viewed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    path       VARCHAR(200) NOT NULL,
    route      VARCHAR(20) NOT NULL,
    person     BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_page_views_viewed_at ON page_views (viewed_at);
CREATE INDEX IF NOT EXISTS idx_page_views_visitor ON page_views (visitor_id);
