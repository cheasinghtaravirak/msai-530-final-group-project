import { ActionIcon, Button, CopyButton, Textarea, ThemeIcon, Tooltip, UnstyledButton } from "@mantine/core";
import { useReducedMotion } from "@mantine/hooks";
import {
  IconArrowUp,
  IconCheck,
  IconCopy,
  IconDownload,
  IconFileDownload,
  IconInfoCircle,
  IconPlus,
  IconSparkles,
} from "@tabler/icons-react";
import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { flushSync } from "react-dom";

import { ApiError, apiStream } from "../../api/client";
import type { AnalystAnswer, AnalystEvent } from "../../api/types";
import { useAuth } from "../../auth/AuthContext";
import { branchIds, type CurrentUser } from "../../auth/roles";
import { BRANCH_TZ, today } from "../../ui";
import { AnalystChart } from "./AnalystChart";

type Turn =
  | { id: string; question: string; phase: "thinking"; steps: string[] }
  | { id: string; question: string; phase: "answered"; answer: AnalystAnswer }
  | { id: string; question: string; phase: "failed"; message: string };

/** What each analyst tool shows while it runs, and how the answer's footer names what it checked. */
const TOOL_LABEL: Record<string, { step: string; checked: string | null }> = {
  dashboard: { step: "Reading your dashboard", checked: "the dashboard" },
  sales_history: { step: "Reading sales history", checked: "sales history" },
  stock: { step: "Checking stock", checked: "stock" },
  find_products: { step: "Looking up products", checked: "products" },
  list_branches: { step: "Listing branches", checked: "branches" },
  reorders: { step: "Reviewing reorder suggestions", checked: "reorder suggestions" },
  sales_alerts: { step: "Checking sales alerts", checked: "sales alerts" },
  forecast: { step: "Reading the forecast", checked: "the forecast" },
  calculate: { step: "Calculating", checked: null },
  show_chart: { step: "Drawing a chart", checked: null },
  histogram: { step: "Drawing a distribution", checked: null },
  describe: { step: "Summarising the numbers", checked: null },
};

const SUGGESTIONS = [
  "How did sales this week compare with last week?",
  "Which products sold the most yesterday?",
  "What is out of stock or running low?",
  "Which reorder suggestions are the largest, and why?",
  "Which category earns the most revenue this month?",
];

const HISTORY_TURNS = 4;

type ReportTarget = { kind: "conversation" } | { kind: "turn"; id: string };
type Report = { target: ReportTarget; generatedAt: Date };

interface ReportMeta {
  title: string;
  generatedAt: string;
  preparedFor: string;
  scope: string;
}

/** Set on <html> while a report prints. styles.css hides the app around the thread and lays it out for A4. */
const REPORT_CLASS = "analyst-report-mode";

const GENERATED_AT = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
  timeZone: BRANCH_TZ,
});

function reportMeta(user: CurrentUser | null, generatedAt: Date): ReportMeta {
  const branches = branchIds(user, ["HQ_ADMIN", "BRANCH_MANAGER"]);
  return {
    title: "Retail Ops · AI analyst report",
    generatedAt: GENERATED_AT.format(generatedAt),
    preparedFor: user?.full_name ?? "",
    scope:
      branches === null ? "All branches" : `${branches.length === 1 ? "Branch" : "Branches"} ${branches.join(", ")}`,
  };
}

/** Only answered, non-refused turns go into a report. */
function inReport(turn: Turn): boolean {
  return turn.phase === "answered" && turn.answer.status === "OK";
}

function stepLabel(tool: string): string {
  return TOOL_LABEL[tool]?.step ?? `Using ${tool.replaceAll("_", " ")}`;
}

function checkedSummary(answer: AnalystAnswer): string {
  const checked = answer.tools_used
    .map((tool) => (tool in TOOL_LABEL ? TOOL_LABEL[tool].checked : tool.replaceAll("_", " ")))
    .filter(Boolean);
  const seconds = `${Math.max(1, Math.round(answer.latency_ms / 1000))} s`;
  return checked.length ? `Checked ${checked.join(", ")} · ${seconds}` : seconds;
}

function greeting(fullName: string | undefined): string {
  const hour = new Date().getHours();
  const part = hour < 12 ? "morning" : hour < 18 ? "afternoon" : "evening";
  const first = fullName?.trim().split(/\s+/)[0];
  return first ? `Good ${part}, ${first}` : `Good ${part}`;
}

function loadTurns(key: string): Turn[] {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) ?? "[]") as Turn[];
    if (!Array.isArray(saved)) return [];
    // Turns saved before charts existed have no charts field.
    return saved
      .filter((t) => t.phase !== "thinking")
      .map((t) => (t.phase === "answered" ? { ...t, answer: { ...t.answer, charts: t.answer.charts ?? [] } } : t));
  } catch {
    return [];
  }
}

function saveTurns(key: string, turns: Turn[]) {
  try {
    sessionStorage.setItem(key, JSON.stringify(turns.filter((t) => t.phase !== "thinking")));
  } catch {
    /* storage unavailable: the chat lasts until the page is left */
  }
}

export function AnalystPage() {
  const { user } = useAuth();
  const storageKey = `retail.analyst.${user?.user_id ?? "anonymous"}`;
  const [turns, setTurns] = useState<Turn[]>(() => loadTurns(storageKey));
  const [draft, setDraft] = useState("");
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const reduceMotion = useReducedMotion();
  const busy = turns.some((t) => t.phase === "thinking");
  const empty = turns.length === 0;
  const [report, setReport] = useState<Report | null>(null);
  const reportable = turns.some(inReport);

  useEffect(() => saveTurns(storageKey, turns), [storageKey, turns]);

  useLayoutEffect(() => {
    if (!report) return;
    const root = document.documentElement;
    const title = document.title;
    root.classList.add(REPORT_CLASS);
    document.title = `AI analyst report ${today()}`;
    return () => {
      root.classList.remove(REPORT_CLASS);
      document.title = title;
    };
  }, [report]);

  // Ctrl/Cmd+P prints the same report as the button, for the whole conversation.
  useEffect(() => {
    if (!reportable) return;
    const before = () =>
      flushSync(() => setReport((r) => r ?? { target: { kind: "conversation" }, generatedAt: new Date() }));
    const after = () => setReport(null);
    window.addEventListener("beforeprint", before);
    window.addEventListener("afterprint", after);
    return () => {
      window.removeEventListener("beforeprint", before);
      window.removeEventListener("afterprint", after);
    };
  }, [reportable]);

  /** Two frames let the charts' ResponsiveContainer re-measure to the report width before printing. */
  async function printReport(target: ReportTarget) {
    flushSync(() => setReport({ target, generatedAt: new Date() }));
    await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
    window.print();
  }

  useEffect(() => composerRef.current?.focus(), []);

  useEffect(() => {
    if (turns.length) endRef.current?.scrollIntoView({ block: "end", behavior: reduceMotion ? "auto" : "smooth" });
  }, [turns, reduceMotion]);

  function update(id: string, next: (turn: Turn) => Turn) {
    setTurns((all) => all.map((t) => (t.id === id ? next(t) : t)));
  }

  async function send(text: string, base: Turn[] = turns) {
    const question = text.trim();
    if (!question || busy) return;
    const id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
    const history = base
      .flatMap((t) => (t.phase === "answered" && t.answer.status === "OK" ? [t] : []))
      .slice(-HISTORY_TURNS)
      .map((t) => ({ question: t.question, answer: t.answer.answer }));
    const fail = (message: string): Turn => ({ id, question, phase: "failed", message });

    setTurns([...base, { id, question, phase: "thinking", steps: [] }]);
    setDraft("");
    try {
      await apiStream<AnalystEvent>("/analytics/analyst/ask", { question, history }, (event) => {
        if (event.type === "step") {
          const label = stepLabel(event.tool);
          update(id, (t) =>
            t.phase === "thinking" && t.steps.at(-1) !== label ? { ...t, steps: [...t.steps, label] } : t,
          );
        } else if (event.type === "answer") {
          update(id, () => ({ id, question, phase: "answered", answer: event }));
        } else {
          update(id, () => fail(event.message));
        }
      });
      update(id, (t) => (t.phase === "thinking" ? fail("The answer did not arrive. Try again.") : t));
    } catch (error) {
      update(id, () => fail(error instanceof ApiError ? error.message : "Something went wrong. Try again."));
    }
    composerRef.current?.focus();
  }

  function newChat() {
    setTurns([]);
    setDraft("");
    composerRef.current?.focus();
  }

  return (
    <div className="analyst" data-empty={empty || undefined}>
      {empty ? (
        <header className="analyst-hello">
          <ThemeIcon variant="light" size={44} radius={12} aria-hidden>
            <IconSparkles size={22} stroke={1.7} />
          </ThemeIcon>
          <h1 className="analyst-greeting">{greeting(user?.full_name)}</h1>
          <p className="analyst-lede">
            Ask about sales, stock, branches and products. Every figure comes from your data.
          </p>
        </header>
      ) : (
        <header className="analyst-bar">
          <h1 className="analyst-title">AI analyst</h1>
          <div className="analyst-bar-actions">
            {reportable && (
              <Button
                variant="subtle"
                color="gray"
                size="sm"
                leftSection={<IconDownload size={16} />}
                onClick={() => printReport({ kind: "conversation" })}
              >
                Download report
              </Button>
            )}
            <Button variant="subtle" color="gray" size="sm" leftSection={<IconPlus size={16} />} onClick={newChat}>
              New chat
            </Button>
          </div>
        </header>
      )}

      {!empty && <ReportHead meta={reportMeta(user, report?.generatedAt ?? new Date())} />}

      {!empty && (
        <div className="analyst-thread" aria-live="polite">
          {turns.map((turn) => (
            <TurnView
              key={turn.id}
              turn={turn}
              busy={busy}
              reporting={report !== null}
              outOfReport={!inReport(turn) || (report?.target.kind === "turn" && report.target.id !== turn.id)}
              onRetry={() =>
                send(
                  turn.question,
                  turns.filter((t) => t.id !== turn.id),
                )
              }
              onPrint={() => printReport({ kind: "turn", id: turn.id })}
            />
          ))}
        </div>
      )}

      {!empty && (
        <p className="analyst-report-foot">
          Every figure in this report was checked against the company&apos;s data when the answer was given.
        </p>
      )}

      <div className="analyst-dock">
        <form
          className="analyst-composer"
          onSubmit={(e: FormEvent) => {
            e.preventDefault();
            send(draft);
          }}
        >
          <Textarea
            ref={composerRef}
            aria-label="Question"
            placeholder="Ask about sales, stock or a product…"
            variant="unstyled"
            autosize
            minRows={1}
            maxRows={8}
            maxLength={500}
            value={draft}
            onChange={(e) => setDraft(e.currentTarget.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                send(draft);
              }
            }}
            classNames={{ root: "analyst-field", input: "analyst-input" }}
          />
          <ActionIcon
            type="submit"
            className="analyst-send"
            size={36}
            radius="xl"
            aria-label="Send"
            disabled={!draft.trim() || busy}
          >
            <IconArrowUp size={20} stroke={2} />
          </ActionIcon>
        </form>
        {empty ? (
          <div className="analyst-chips">
            {SUGGESTIONS.map((s) => (
              <UnstyledButton key={s} className="analyst-chip" onClick={() => send(s)}>
                {s}
              </UnstyledButton>
            ))}
          </div>
        ) : (
          <p className="analyst-note">
            Answers use only figures from your data. Check anything important before acting on it.
          </p>
        )}
      </div>
      <div ref={endRef} />
    </div>
  );
}

/** Shown only in report mode; the date comes from the moment printing started. */
function ReportHead({ meta }: { meta: ReportMeta }) {
  return (
    <div className="analyst-report-head">
      <p className="analyst-report-title">{meta.title}</p>
      <p className="analyst-report-meta">
        {[meta.preparedFor && `Prepared for ${meta.preparedFor}`, meta.scope, meta.generatedAt]
          .filter(Boolean)
          .join(" · ")}
      </p>
    </div>
  );
}

function TurnView({
  turn,
  busy,
  reporting,
  outOfReport,
  onRetry,
  onPrint,
}: {
  turn: Turn;
  busy: boolean;
  reporting: boolean;
  outOfReport: boolean;
  onRetry: () => void;
  onPrint: () => void;
}) {
  return (
    <article className="analyst-turn" data-report-skip={outOfReport || undefined}>
      <p className="analyst-question">{turn.question}</p>
      {turn.phase === "thinking" && <Progress steps={turn.steps} />}
      {turn.phase === "answered" && <AnswerView answer={turn.answer} still={reporting} onPrint={onPrint} />}
      {turn.phase === "failed" && (
        <div className="analyst-failed">
          <p>{turn.message}</p>
          <Button variant="subtle" size="compact-sm" onClick={onRetry} disabled={busy}>
            Try again
          </Button>
        </div>
      )}
    </article>
  );
}

function Progress({ steps }: { steps: string[] }) {
  if (steps.length === 0) {
    return (
      <p className="analyst-progress">
        <span className="analyst-pulse" aria-hidden />
        Thinking
      </p>
    );
  }
  return (
    <ul className="analyst-steps" aria-label="Progress">
      {steps.map((step, i) =>
        i < steps.length - 1 ? (
          <li key={i} data-done>
            <IconCheck size={14} stroke={2} aria-hidden />
            {step}
          </li>
        ) : (
          <li key={i}>
            <span className="analyst-pulse" aria-hidden />
            {step}…
          </li>
        ),
      )}
    </ul>
  );
}

type Block = { kind: "p"; text: string } | { kind: "list"; items: string[] };

/** Lines starting with "- " become a list; other lines become paragraphs. */
function blocks(text: string): Block[] {
  const out: Block[] = [];
  for (const line of text.split("\n").map((l) => l.trim())) {
    if (!line) continue;
    const last = out.at(-1);
    if (!line.startsWith("- ")) out.push({ kind: "p", text: line });
    else if (last?.kind === "list") last.items.push(line.slice(2));
    else out.push({ kind: "list", items: [line.slice(2)] });
  }
  return out;
}

function AnswerView({ answer, still, onPrint }: { answer: AnalystAnswer; still: boolean; onPrint: () => void }) {
  if (answer.status === "REFUSED") {
    return (
      <div className="analyst-answer" data-refused>
        <IconInfoCircle size={18} stroke={1.7} aria-hidden />
        <p>{answer.answer}</p>
      </div>
    );
  }
  return (
    <div>
      <div className="analyst-answer">
        {blocks(answer.answer).map((block, i) =>
          block.kind === "p" ? (
            <p key={i}>{block.text}</p>
          ) : (
            <ul key={i}>
              {block.items.map((item, j) => (
                <li key={j}>{item}</li>
              ))}
            </ul>
          ),
        )}
      </div>
      {answer.charts.map((chart, i) => (
        <AnalystChart key={i} spec={chart} still={still} />
      ))}
      <div className="analyst-meta">
        <CopyButton value={answer.answer} timeout={1500}>
          {({ copied, copy }) => (
            <Tooltip label={copied ? "Copied" : "Copy"} openDelay={300}>
              <ActionIcon
                variant="subtle"
                color="gray"
                size="md"
                className="analyst-meta-action"
                aria-label="Copy"
                onClick={copy}
              >
                {copied ? <IconCheck size={16} /> : <IconCopy size={16} stroke={1.7} />}
              </ActionIcon>
            </Tooltip>
          )}
        </CopyButton>
        <Tooltip label="Download this answer" openDelay={300}>
          <ActionIcon
            variant="subtle"
            color="gray"
            size="md"
            className="analyst-meta-action"
            aria-label="Download this answer"
            onClick={onPrint}
          >
            <IconFileDownload size={16} stroke={1.7} />
          </ActionIcon>
        </Tooltip>
        <span className="num">{checkedSummary(answer)}</span>
      </div>
    </div>
  );
}
