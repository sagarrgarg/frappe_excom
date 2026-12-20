import { useCallback, useEffect, useRef, useState } from "react";
import { useFrappeFileUpload, useFrappePostCall } from "frappe-react-sdk";
import { FileSpreadsheet, Linkedin, UserPlus } from "lucide-react";
import { toast } from "sonner";
import { useFrappeGetCall } from "@/lib/api";
import { Button, Chip, EmptyState, type Accent } from "../primitives";
import { toastError } from "../ErrorDialog";
import { parseError } from "../../lib/errors";
import { Link } from "react-router-dom";
import type { AgentDetail, AIPerson, ResearchSummary, WebsiteCounts } from "../../types/agents";
import { LinkedInLink, M, Panel, Stat, useAgentAction } from "./bits";

/** Excom AI Company.status, in the order research moves through. */
const COMPANY_ORDER = ["New", "Profiled", "Contacts found", "No contacts", "Qualified", "Promoted", "Excluded"];
/** Excom AI Person.email_status. */
const EMAIL_ORDER = ["Verified", "Risky", "Guess", "Unknown", "Invalid"];
const EMAIL_ACCENT: Record<string, Accent> = { Verified: "green", Risky: "amber", Guess: "neutral", Unknown: "neutral", Invalid: "rose" };
const EMAIL_HINT: Record<string, string> = {
  Verified: "The mailbox exists",
  Risky: "The domain accepts any address, so it cannot be confirmed",
  Guess: "Built from the company's usual pattern, not checked",
  Unknown: "Not checked yet",
  Invalid: "Mail would bounce",
};

/** Address sources worth naming on a row: the paid people providers (HLD-009). */
const PROVIDER_SOURCES = new Set(["Apollo", "Prospeo"]);

function ordered(counts: Record<string, number>, order: string[]): [string, number][] {
  const known = order.filter((k) => counts[k]).map((k) => [k, counts[k]] as [string, number]);
  const other = Object.entries(counts).filter(([k, n]) => n && !order.includes(k)).map(([k, n]) => [k || "Not set", n] as [string, number]);
  return [...known, ...other];
}

/** What research has found for this agent: companies, people, a Volza import, and people ready to become leads. */
export function ResearchTab({ d }: { d: AgentDetail }) {
  const name = d.agent.name;
  const { data, error, mutate } = useFrappeGetCall<{ message: ResearchSummary }>(M.researchSummary, { name }, `research-${name}`, { revalidateOnFocus: false });
  const s = data?.message;
  const companies = s ? ordered(s.companies || {}, COMPANY_ORDER) : [];
  const people = s ? ordered(s.people || {}, EMAIL_ORDER) : [];
  const peopleTotal = people.reduce((n, [, c]) => n + c, 0);
  return (
    <div className="space-y-2">
      {error && <p role="alert" className="text-sm text-crayon-rose-text">{parseError(error).message}</p>}
      <div className="grid grid-cols-1 laptop:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] gap-2 items-start">
        <Panel title={s ? `Companies found: ${s.total}` : "Companies found"}>
          {!s ? <p className="text-sm text-ink-3">Loading…</p> : companies.length === 0 ? <p className="text-sm text-ink-3">None yet.</p> : (
            <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_minmax(0,1fr)] gap-2">
              {companies.map(([k, n]) => <Stat key={k} label={k} value={n} tone={k === "Excluded" ? "rose" : undefined} />)}
            </div>
          )}
          {s && companies.some(([k]) => k === "Excluded") && <p className="text-xs text-ink-3 mt-2">Excluded: existing customers, open deals, do-not-contact and the like. They are never written to.</p>}
        </Panel>
        <Panel title={s ? `People found: ${peopleTotal}` : "People found"}>
          {!s ? <p className="text-sm text-ink-3">Loading…</p> : people.length === 0 ? <p className="text-sm text-ink-3">None yet.</p> : (
            <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_minmax(0,1fr)] gap-2">
              {people.map(([k, n]) => <Stat key={k} label={k} value={n} hint={EMAIL_HINT[k]} tone={k === "Invalid" ? "rose" : k === "Risky" ? "amber" : undefined} />)}
            </div>
          )}
        </Panel>
      </div>
      {s?.websites && <Websites w={s.websites} total={s.total} />}
      {d.can_change && <VolzaImport agent={name} onQueued={() => mutate()} />}
      <ReadyPeople agent={name} canPromote={d.can_change} onPromoted={() => mutate()} />
      <LinkedInOnly agent={name} />
    </div>
  );
}

/**
 * Companies without a website (Volza gives none): the agent looks each one up in Apollo by name and
 * country, once, and only a clear match is taken. Said in plain words, with the one thing to do when
 * Apollo is off.
 */
function Websites({ w, total }: { w: WebsiteCounts; total: number }) {
  const missing = w.waiting + w.not_found + w.skipped;
  if (!missing && !w.found) return null;
  return (
    <Panel title={`Websites: ${w.known} of ${total} companies have one`}>
      <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_minmax(0,1fr)] gap-2">
        <Stat label="Found by Apollo" value={w.found} hint="Looked up by name and country; the website was read and the company scored again" />
        <Stat label="Waiting" value={w.waiting} hint="Still to be looked up, a few every two minutes" />
        <Stat label="Not found" value={w.not_found} hint="Apollo had no clear match; the company's notes say why. Not paid for again." />
      </div>
      {w.apollo && w.budget === false ? (
        <p className="text-xs text-crayon-amber-text mt-2">
          {w.waiting ? `${w.waiting} companies wait for a website. ` : ""}
          Set a monthly budget on Apollo in <Link to="/admin/ai-setup" className="underline">AI setup</Link> to start looking
          them up: about one credit each, and never past the budget.
        </p>
      ) : w.apollo ? (
        <p className="text-xs text-ink-3 mt-2">
          Companies without a website are looked up in Apollo by name and country, about one credit each, within Apollo's
          monthly budget. Names too general to match, existing customers and names already looked up cost nothing. When a
          clear match is found, the agent reads the site and goes on to find the buyers there.
          {w.skipped ? ` ${w.skipped} below the fit bar are left out.` : ""}
        </p>
      ) : (
        <p className="text-xs text-crayon-amber-text mt-2">
          {w.waiting ? `${w.waiting} companies wait for a website. ` : ""}
          Switch on Apollo in <Link to="/admin/ai-setup" className="underline">AI setup</Link> to look them up.
        </p>
      )}
    </Panel>
  );
}

function VolzaImport({ agent, onQueued }: { agent: string; onQueued: () => void }) {
  const input = useRef<HTMLInputElement>(null);
  const { upload, loading: uploading, progress } = useFrappeFileUpload();
  const importVolza = useAgentAction(M.importVolza);
  const [file, setFile] = useState<File | null>(null);
  const go = async () => {
    if (!file) return;
    let url = "";
    try { url = (await upload(file, { isPrivate: true })).file_url; } catch (e) { toastError(e, "Could not upload the file"); return; }
    const r = await importVolza.run({ name: agent, file_url: url }, "Import queued: the companies appear here as they are read. See Activity.", "Could not start the import");
    if (r) { setFile(null); if (input.current) input.current.value = ""; onQueued(); }
  };
  const busy = uploading || importVolza.loading;
  return (
    <Panel title="Import from Volza">
      <p className="text-sm text-ink-2">Export importers from Volza as CSV or Excel and upload the file. The agent reads it, leaves out existing customers and do-not-contact companies, and researches the rest, looking up in Apollo the websites the file does not give.</p>
      <div className="flex items-center gap-2 flex-wrap mt-3 min-w-0">
        <input ref={input} id={`volza-${agent}`} type="file" accept=".csv,.xlsx,.xls,text/csv,application/vnd.ms-excel,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" className="sr-only"
          onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        <Button size="sm" onClick={() => input.current?.click()} disabled={busy}><FileSpreadsheet />{file ? "Choose another file" : "Choose a file"}</Button>
        {file && <span className="text-sm text-ink-1 truncate min-w-0 max-w-full">{file.name}</span>}
        <Button size="sm" variant="primary" disabled={!file || busy} onClick={go}>
          {uploading ? `Uploading… ${Math.round(progress || 0)}%` : importVolza.loading ? "Starting…" : "Import"}
        </Button>
      </div>
    </Panel>
  );
}

/**
 * People research marked Ready, for this agent (excom_ai.api.research_people: owners cannot read
 * research records directly).
 */
function ReadyPeople({ agent, canPromote, onPromoted }: { agent: string; canPromote: boolean; onPromoted: () => void }) {
  const { call } = useFrappePostCall(M.researchPeople);
  const promote = useAgentAction(M.promotePerson);
  const [rows, setRows] = useState<AIPerson[] | null>(null);
  const [companyNames, setCompanyNames] = useState<Record<string, string>>({});
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    setErr("");
    try {
      const p = await call({ name: agent, status: "Ready", limit: 200 });
      const people = (p?.message ?? []) as AIPerson[];
      setCompanyNames(Object.fromEntries(people.map((x) => [x.company, x.company_name || x.company])));
      setRows(people);
    } catch (e) {
      setErr(parseError(e).message || "Could not load the people");
      setRows([]);
    }
  }, [call, agent]);
  useEffect(() => { load(); }, [load]);

  const doPromote = async (p: AIPerson) => {
    setBusy(p.name);
    const r = await promote.run({ name: agent, person: p.name }, "", "Could not make a lead");
    setBusy(null);
    if (!r) return;
    const out = r as { lead?: string; created?: boolean };
    toast.success(out.created === false ? `Already a lead${out.lead ? `: ${out.lead}` : ""}` : `Lead created${out.lead ? `: ${out.lead}` : ""}`);
    setRows((rs) => (rs ?? []).filter((x) => x.name !== p.name));
    onPromoted();
  };

  return (
    <Panel title={rows ? `Ready to become leads: ${rows.length}${rows.length === 200 ? "+" : ""}` : "Ready to become leads"}>
      {err ? (
        <p role="alert" className="text-sm text-crayon-rose-text">{err}</p>
      ) : !rows ? (
        <p className="text-sm text-ink-3">Loading…</p>
      ) : rows.length === 0 ? (
        <EmptyState compact icon={<UserPlus />} title="Nobody is ready yet" hint="People whose address has been found and checked appear here." />
      ) : (
        <ul className="-mx-3 -mb-3 divide-y divide-border">
          {rows.map((p) => (
            <li key={p.name} className="flex items-center gap-2 px-3 py-2 min-w-0 flex-wrap">
              <div className="min-w-0 flex-1 basis-48">
                <p className="text-sm text-ink-1 truncate">{p.full_name || p.email}</p>
                <p className="text-xs text-ink-3 truncate">{p.email}{p.title ? ` · ${p.title}` : ""}{p.company ? ` · ${companyNames[p.company] || p.company}` : ""}</p>
              </div>
              <LinkedInLink url={p.linkedin_url} />
              {p.email_source && PROVIDER_SOURCES.has(p.email_source) && (
                <Chip size="sm" accent="violet" label={`From ${p.email_source}`}
                  title={p.verified_by ? `Address from ${p.email_source}, confirmed by ${p.verified_by}` : `Address from ${p.email_source}`} />
              )}
              {p.email_status && <Chip size="sm" accent={EMAIL_ACCENT[p.email_status] ?? "neutral"} label={p.email_status} title={EMAIL_HINT[p.email_status]} />}
              {canPromote && <Button size="sm" disabled={busy === p.name} onClick={() => doPromote(p)}><UserPlus />{busy === p.name ? "Working…" : "Promote to lead"}</Button>}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

/**
 * People Apollo or Prospeo found with a LinkedIn profile but no address (HLD-009). The agent never
 * writes to them; they are listed so the owner can, by hand, on LinkedIn.
 */
function LinkedInOnly({ agent }: { agent: string }) {
  const { call } = useFrappePostCall(M.researchPeople);
  const [rows, setRows] = useState<AIPerson[] | null>(null);
  const [err, setErr] = useState("");

  const load = useCallback(async () => {
    setErr("");
    try {
      const p = await call({ name: agent, linkedin_only: 1, limit: 100 });
      setRows((p?.message ?? []) as AIPerson[]);
    } catch (e) {
      setErr(parseError(e).message || "Could not load the people");
      setRows([]);
    }
  }, [call, agent]);
  useEffect(() => { load(); }, [load]);

  return (
    <Panel title={rows ? `On LinkedIn only: ${rows.length}${rows.length === 100 ? "+" : ""}` : "On LinkedIn only"}>
      {err ? (
        <p role="alert" className="text-sm text-crayon-rose-text">{err}</p>
      ) : !rows ? (
        <p className="text-sm text-ink-3">Loading…</p>
      ) : rows.length === 0 ? (
        <EmptyState compact icon={<Linkedin />} title="Nobody here" hint="People found with a LinkedIn profile but no email appear here." />
      ) : (
        <>
          <p className="text-xs text-ink-3 mb-2">No email was found for these people, so the agent will not write to them. You can, on LinkedIn.</p>
          <ul className="-mx-3 -mb-3 divide-y divide-border border-t border-border">
            {rows.map((p) => (
              <li key={p.name} className="flex items-center gap-2 px-3 py-2 min-w-0">
                <div className="min-w-0 flex-1">
                  <p className="text-sm text-ink-1 truncate">{p.full_name || "Name hidden"}</p>
                  <p className="text-xs text-ink-3 truncate">{[p.title, p.company_name || p.company].filter(Boolean).join(" · ")}</p>
                </div>
                <LinkedInLink url={p.linkedin_url} />
              </li>
            ))}
          </ul>
        </>
      )}
    </Panel>
  );
}
