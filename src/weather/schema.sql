 -- One row per measurement, as the source sent it, without aggregation.
CREATE TABLE observations (
    provider    text        NOT NULL,
    dataset     text        NOT NULL,
    station_id  text        NOT NULL,
    observed_at timestamptz NOT NULL,
    temperature double precision,  -- °C
    pressure    double precision,  -- hPa
    wind_speed  double precision,  -- m/s
    raw         jsonb       NOT NULL,  -- the source's row, unmodified
    -- Also the index for reading one station between two dates.
    PRIMARY KEY (provider, dataset, station_id, observed_at)
);

-- One row per window already downloaded. In the Antarctic dataset a window is
-- one station and one calendar month in Madrid.
CREATE TABLE coverage (
    provider        text        NOT NULL,
    dataset         text        NOT NULL,
    station_id      text        NOT NULL,
    window_start    timestamptz NOT NULL,  -- included
    window_end      timestamptz NOT NULL,  -- not included
    last_queried_at timestamptz NOT NULL,
    complete        boolean     NOT NULL,  -- the window has ended and every row arrived
    PRIMARY KEY (provider, dataset, station_id, window_start),
    CHECK (window_start < window_end)
);
