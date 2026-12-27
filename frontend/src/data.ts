export const units = { wind_speed: "m/s", temperature: "°C", pressure: "hPa" };
export type Field = keyof typeof units;
export interface Range {
  start: string;
  through: string;
}
interface Counts {
  samples: Record<Field, number>;
  coverage: Record<Field, number | null>;
  expected_samples: number;
}
type Reading = { datetime: string } & Record<Field, number | null> &
  Partial<Counts>;
interface Result {
  station_id: string;
  summary: Counts;
  data: Reading[];
}
const names: Record<string, string> = {
  "89064": "Juan Carlos I",
  "89070": "Gabriel de Castilla",
};

// Move the calendar date without applying the browser's local time zone.
function nextDay(date: string) {
  const day = new Date(date);
  day.setUTCDate(day.getUTCDate() + 1);
  return day.toISOString().slice(0, 10);
}

async function request(path: string, signal: AbortSignal) {
  const response = await fetch("/api/" + path, { signal });
  if (!response.ok)
    throw new Error(
      response.status === 422
        ? "Check the date range."
        : "Weather API unavailable.",
    );
  return response.json();
}

export async function observations(
  range: Range,
  field: Field,
  aggregation: string,
  signal: AbortSignal,
) {
  const stations: { station_id: string }[] = await request("stations", signal);
  const params = new URLSearchParams({
    fields: field,
    aggregation,
    start: range.start + "T00:00:00",
    end: nextDay(range.through) + "T00:00:00",
  });
  for (const station of stations) params.append("station", station.station_id);
  const { results }: { results: Result[] } = await request(
    "observations?" + params,
    signal,
  );
  // Keep the UTC offset in the key to distinguish both 02:00 readings in October.
  const times = new Set<string>();
  const series = results.map(({ station_id, summary, data }) => {
    const values = new Map<string, number | null>();
    let sum = 0;
    for (const row of data) {
      times.add(row.datetime);
      const value = row[field];
      values.set(row.datetime, value);
      if (value !== null) sum += value * (row.samples?.[field] ?? 1);
    }
    const count = summary.samples[field];
    return {
      id: station_id,
      name: names[station_id] ?? station_id,
      values,
      count,
      expected: summary.expected_samples,
      mean: count ? sum / count : null,
      coverage: summary.coverage[field],
    };
  });
  const dates = Array.from(times).sort((a, b) => Date.parse(a) - Date.parse(b));
  // Raw responses omit missing timestamps. Insert gaps even if both stations are silent.
  if (aggregation === "none" && dates.length) {
    const step = 600000;
    const formatter = new Intl.DateTimeFormat("sv-SE", {
      timeZone: "Europe/Madrid",
      dateStyle: "short",
      timeStyle: "medium",
    });
    const offset = new Intl.DateTimeFormat("en", {
      timeZone: "Europe/Madrid",
      timeZoneName: "longOffset",
    });
    const timeline = [];
    let cursor = Date.parse(dates[0]);
    for (const date of dates) {
      while (cursor < Date.parse(date)) {
        const zone = offset
          .formatToParts(cursor)
          .find((p) => p.type === "timeZoneName")!
          .value.slice(3);
        timeline.push(formatter.format(cursor).replace(" ", "T") + zone);
        cursor += step;
      }
      timeline.push(date);
      cursor = Date.parse(date) + step;
    }
    return { dates: timeline, series };
  }
  return { dates, series };
}

export type Dataset = Awaited<ReturnType<typeof observations>>;
