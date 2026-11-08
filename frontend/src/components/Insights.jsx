import { useState } from "react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { formatDay, formatINR, formatINRWhole, formatMonth } from "../format.js";

const PALETTE = [
  "#4f8cff", "#34d399", "#f59e0b", "#f87171", "#a78bfa",
  "#22d3ee", "#fb923c", "#e879f9", "#a3e635", "#94a3b8",
];

const tooltipStyle = {
  backgroundColor: "#1c2027",
  border: "1px solid #2a2f3a",
  borderRadius: 8,
  color: "#e5e7eb",
};

// Animations are disabled throughout: they run on requestAnimationFrame, which
// browsers freeze in hidden tabs, so a PWA restored from the background could
// otherwise show charts frozen at zero size.
function ChartCard({ title, children, id }) {
  return (
    <div className="chart-card" id={id}>
      <h3>{title}</h3>
      {children}
    </div>
  );
}

// Holdings are read one kind at a time: a fund, a share and a bond are valued by
// different things, so one mixed table answers none of them well. Anything in
// another investment category still shows, under "Other".
const HOLDING_TABS = [
  { key: "Mutual Funds", label: "Mutual funds", empty: "No mutual funds yet." },
  { key: "Stocks", label: "Stocks", empty: "No stocks yet." },
  { key: "Bonds", label: "Bonds", empty: "No bonds yet — add one with the category Bonds." },
];

export default function Insights({
  stats, onValueInvestment, onSyncPrices, onSyncStocks, onFixSymbol, pricing, onFixFund,
}) {
  // Before the early return below: hooks can't be called conditionally.
  const [holdingTab, setHoldingTab] = useState(null);
  if (!stats) return <div className="panel">Loading…</div>;
  const {
    monthly, categories, daily, top,
    balance_series: balanceSeries = [],
    month_comparison: monthComparison = [],
    category_trends: categoryTrends = { categories: [], data: [] },
    investments = { by_type: [], holdings: [] },
    net_worth_series: netWorthRaw = [],
  } = stats;
  // Every point needs a `date` to be placed on the axis. An older server still
  // sends month-keyed points, and reading .date off those threw during render —
  // which unmounts the whole app, not just this chart. Drop what we can't plot.
  const netWorth = netWorthRaw.filter((d) => d.date);

  const knownTypes = new Set(HOLDING_TABS.map((t) => t.key));
  const holdingTabs = investments.holdings.some((h) => !knownTypes.has(h.type))
    ? [...HOLDING_TABS, { key: "Other", label: "Other", empty: "" }]
    : HOLDING_TABS;
  const tabHoldings = (key) =>
    investments.holdings.filter((h) =>
      key === "Other" ? !knownTypes.has(h.type) : h.type === key
    );
  // Open on the first tab that has anything, until one is picked.
  const activeTab =
    holdingTabs.find((t) => t.key === holdingTab) ??
    holdingTabs.find((t) => tabHoldings(t.key).length > 0) ??
    holdingTabs[0];
  const visibleHoldings = tabHoldings(activeTab.key);

  // Trim the day-of-month comparison to days that actually have data, so the
  // chart doesn't trail a flat line to day 31 early in the month.
  const comparison = monthComparison.filter(
    (d) => d.this_month !== null || d.last_month !== null
  );
  const hasData = monthly.length > 0;

  if (!hasData) {
    return (
      <div className="panel">
        <div className="empty-state">
          <p>No data to chart yet — sync some transactions first.</p>
        </div>
      </div>
    );
  }

  return (
    <div className="insights-grid">
      <ChartCard title="Income vs expenses — last 12 months">
        <ResponsiveContainer width="100%" height={260}>
          <BarChart data={monthly}>
            <CartesianGrid strokeDasharray="3 3" stroke="#2a2f3a" />
            <XAxis dataKey="month" tickFormatter={formatMonth} stroke="#7b8494" fontSize={12} />
            <YAxis stroke="#7b8494" fontSize={12} tickFormatter={(v) => formatINRWhole(v)} width={90} />
            <Tooltip
              contentStyle={tooltipStyle}
              formatter={(v) => formatINRWhole(v)}
              labelFormatter={formatMonth}
            />
            <Legend />
            <Bar isAnimationActive={false} dataKey="income" name="Income" fill="#34d399" radius={[4, 4, 0, 0]} />
            <Bar isAnimationActive={false} dataKey="expense" name="Expenses" fill="#f87171" radius={[4, 4, 0, 0]} />
          </BarChart>
        </ResponsiveContainer>
      </ChartCard>

      {balanceSeries.length > 0 && (
        <ChartCard title="Balance over time">
          <ResponsiveContainer width="100%" height={220}>
            <AreaChart data={balanceSeries}>
              <defs>
                <linearGradient id="balanceFill" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="#34d399" stopOpacity={0.35} />
                  <stop offset="100%" stopColor="#34d399" stopOpacity={0} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="3 3" stroke="#2a2f3a" />
              <XAxis dataKey="month" tickFormatter={formatMonth} stroke="#7b8494" fontSize={12} />
              <YAxis stroke="#7b8494" fontSize={12} tickFormatter={formatINRWhole} width={70} />
              <Tooltip
                contentStyle={tooltipStyle}
                formatter={(v) => formatINRWhole(v)}
                labelFormatter={formatMonth}
              />
              <Area isAnimationActive={false} type="monotone" dataKey="balance" name="Balance" stroke="#34d399"
                    fill="url(#balanceFill)" strokeWidth={2} />
            </AreaChart>
          </ResponsiveContainer>
        </ChartCard>
      )}

      {comparison.length > 0 && (
        <ChartCard title="This month vs last — cumulative spend">
          <ResponsiveContainer width="100%" height={220}>
            <LineChart data={comparison}>
              <CartesianGrid strokeDasharray="3 3" stroke="#2a2f3a" />
              <XAxis dataKey="day" stroke="#7b8494" fontSize={12}
                     label={{ value: "day of month", position: "insideBottom", offset: -2,
                              fill: "#7b8494", fontSize: 11 }} />
              <YAxis stroke="#7b8494" fontSize={12} tickFormatter={formatINRWhole} width={70} />
              <Tooltip contentStyle={tooltipStyle} formatter={(v) => formatINRWhole(v)}
                       labelFormatter={(d) => `Day ${d}`} />
              <Legend wrapperStyle={{ fontSize: 12 }} />
              <Line isAnimationActive={false} type="monotone" dataKey="last_month" name="Last month" stroke="#7b8494"
                    strokeDasharray="4 4" strokeWidth={2} dot={false} connectNulls />
              <Line isAnimationActive={false} type="monotone" dataKey="this_month" name="This month" stroke="#4f8cff"
                    strokeWidth={2} dot={false} connectNulls />
            </LineChart>
          </ResponsiveContainer>
        </ChartCard>
      )}

      <ChartCard title={`Spending by category — ${formatMonth(stats.month)}`}>
        {categories.length === 0 ? (
          <p className="muted center">No expenses this month.</p>
        ) : (
          <ResponsiveContainer width="100%" height={260}>
            <PieChart>
              <Pie
                isAnimationActive={false}
                              data={categories}
                dataKey="total"
                nameKey="category"
                innerRadius={55}
                outerRadius={95}
                paddingAngle={2}
              >
                {categories.map((entry, i) => (
                  <Cell key={entry.category} fill={PALETTE[i % PALETTE.length]} />
                ))}
              </Pie>
              <Tooltip contentStyle={tooltipStyle} formatter={(v) => formatINRWhole(v)} />
              <Legend />
            </PieChart>
          </ResponsiveContainer>
        )}
      </ChartCard>

      <ChartCard title={`Daily spend — ${formatMonth(stats.month)}`}>
        <ResponsiveContainer width="100%" height={220}>
          <AreaChart data={daily}>
            <defs>
              <linearGradient id="spendFill" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#4f8cff" stopOpacity={0.45} />
                <stop offset="100%" stopColor="#4f8cff" stopOpacity={0.05} />
              </linearGradient>
            </defs>
            <CartesianGrid strokeDasharray="3 3" stroke="#2a2f3a" />
            <XAxis dataKey="date" tickFormatter={formatDay} stroke="#7b8494" fontSize={12} />
            <YAxis stroke="#7b8494" fontSize={12} tickFormatter={(v) => formatINRWhole(v)} width={90} />
            <Tooltip
              contentStyle={tooltipStyle}
              formatter={(v) => [formatINRWhole(v), "Spent"]}
              labelFormatter={formatDay}
            />
            <Area isAnimationActive={false} type="monotone" dataKey="spent" stroke="#4f8cff" fill="url(#spendFill)" strokeWidth={2} />
          </AreaChart>
        </ResponsiveContainer>
      </ChartCard>

      <ChartCard title={`Top merchants — ${formatMonth(stats.month)}`}>
        {top.length === 0 ? (
          <p className="muted center">Nothing yet.</p>
        ) : (
          <ul className="top-list">
            {top.map((t, i) => (
              <li key={t.counterparty}>
                <span className="rank" style={{ background: PALETTE[i % PALETTE.length] }} />
                <span className="name" title={t.counterparty}>
                  {t.counterparty}
                </span>
                <span className="count">{t.count}×</span>
                <span className="total">{formatINRWhole(t.total)}</span>
              </li>
            ))}
          </ul>
        )}
      </ChartCard>

      {/* Investments are excluded from every spending chart above, so this is
          the only place they're visible. Two levels: the category is the type,
          and `instrument` names the specific fund or stock inside it. */}
      {investments.by_type.length > 0 && (
        <ChartCard title="Where your investments sit" id="investments-card">
          <ResponsiveContainer width="100%" height={260}>
            <PieChart>
              <Pie
                isAnimationActive={false}
                data={investments.by_type}
                dataKey="total"
                nameKey="type"
                innerRadius={55}
                outerRadius={95}
                paddingAngle={2}
              >
                {investments.by_type.map((entry, i) => (
                  <Cell key={entry.type} fill={PALETTE[i % PALETTE.length]} />
                ))}
              </Pie>
              <Tooltip contentStyle={tooltipStyle} formatter={(v) => formatINRWhole(v)} />
              <Legend />
            </PieChart>
          </ResponsiveContainer>

          {/* What each type is actually worth, against what went into it. The
              tracker can derive everything else on this page from transactions;
              market value is the one figure it can only be told. */}
          <table className="value-table">
            <thead>
              <tr>
                <th>Type</th>
                <th className="right">Put in</th>
                <th className="right">Worth now</th>
                <th className="right">Gain</th>
                <th aria-label="Update" />
              </tr>
            </thead>
            <tbody>
              {investments.by_type.map((row) => {
                const pct =
                  row.gain == null || !row.invested
                    ? null
                    : (row.gain / row.invested) * 100;
                return (
                  <tr key={row.type}>
                    <td data-label="Type">{row.type}</td>
                    <td className="right" data-label="Put in">
                      {formatINRWhole(row.invested)}
                    </td>
                    <td className="right" data-label="Worth now">
                      {row.value == null ? (
                        <span className="muted">not valued</span>
                      ) : (
                        <>
                          {formatINRWhole(row.value)}
                          {row.valued_at && (
                            <span className="valued-at">
                              as of {formatDay(row.valued_at)}
                            </span>
                          )}
                        </>
                      )}
                    </td>
                    <td
                      className={`right amount ${
                        row.gain == null ? "" : row.gain >= 0 ? "credit" : "debit"
                      }`}
                      data-label="Gain"
                    >
                      {row.gain == null ? (
                        <span className="muted">—</span>
                      ) : (
                        <>
                          {row.gain >= 0 ? "+" : "−"}
                          {formatINRWhole(Math.abs(row.gain))}
                          {pct != null && (
                            <span className="valued-at">
                              {row.gain >= 0 ? "+" : "−"}
                              {Math.abs(pct).toFixed(1)}%
                            </span>
                          )}
                        </>
                      )}
                    </td>
                    <td className="right">
                      {onValueInvestment && (
                        <button
                          className="link-btn"
                          onClick={() =>
                            onValueInvestment(row.type, row.value, row.invested)
                          }
                        >
                          {row.value == null ? "set value" : "update"}
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>

          <p className="chart-note">
            {investments.portfolio_value == null ? (
              <>
                Nothing valued yet. Put in {formatINRWhole(investments.invested_total)} so
                far — set a value to see how it's actually doing.
              </>
            ) : (
              <>
                Valued at {formatINRWhole(investments.portfolio_value)}, a gain of{" "}
                {investments.portfolio_gain >= 0 ? "+" : "−"}
                {formatINRWhole(Math.abs(investments.portfolio_gain))}.
                {investments.partially_valued
                  ? " Covers only the types you've valued — the rest aren't counted either side."
                  : ""}
              </>
            )}
          </p>
        </ChartCard>
      )}

      {investments.holdings.length > 0 && (
        <ChartCard title="Holdings">
          {/* Same columns as the by-type table above, one level down: a fund can
              be valued on its own, and an unvalued one counts at cost rather
              than dragging its category's total to zero. */}
          <div className="tabs" role="tablist" aria-label="Holdings by kind">
            {holdingTabs.map((t) => (
              <button
                key={t.key}
                type="button"
                role="tab"
                aria-selected={t.key === activeTab.key}
                className={`tab ${t.key === activeTab.key ? "active" : ""}`}
                onClick={() => setHoldingTab(t.key)}
              >
                {t.label} ({tabHoldings(t.key).length})
              </button>
            ))}
          </div>
          {visibleHoldings.length === 0 && <p className="chart-note">{activeTab.empty}</p>}
          {onSyncStocks && activeTab.key === "Stocks" && visibleHoldings.length > 0 && (
            <p className="chart-note">
              Stock values are shares held × the latest NSE price (from Yahoo Finance),
              refreshed every week.{" "}
              {investments.stock_prices?.last_synced_at
                ? `Last updated ${formatDay(investments.stock_prices.last_synced_at.slice(0, 10))}. `
                : "Not updated yet. "}
              <button className="link-btn" onClick={onSyncStocks} disabled={pricing}>
                {pricing ? "updating…" : "update prices now"}
              </button>
              {investments.stock_prices?.last_error && (
                <span className="valued-at">{investments.stock_prices.last_error}</span>
              )}
              {investments.stock_prices?.unresolved?.length > 0 && (
                <span className="valued-at">
                  Couldn't match a symbol for:{" "}
                  {investments.stock_prices.unresolved.map((name) => (
                    <button key={name} className="link-btn" onClick={() => onFixSymbol(name)}>
                      {name}
                    </button>
                  ))}
                </span>
              )}
              {investments.stock_prices?.needs_quantity?.length > 0 && (
                <span className="valued-at">
                  Add a quantity to every entry of:{" "}
                  {investments.stock_prices.needs_quantity.join(", ")}
                </span>
              )}
            </p>
          )}
          {onSyncPrices && activeTab.key === "Mutual Funds" && visibleHoldings.length > 0 && (
            <p className="chart-note">
              Mutual fund values come from each fund's published daily price
              {investments.prices?.mode === "live" ? ", refreshed every week" : ""}.{" "}
              {investments.prices?.last_synced_at
                ? `Last updated ${formatDay(investments.prices.last_synced_at.slice(0, 10))}. `
                : "Not updated yet. "}
              <button className="link-btn" onClick={onSyncPrices} disabled={pricing}>
                {pricing ? "updating…" : "update prices now"}
              </button>
              {investments.prices?.last_error && (
                <span className="valued-at">{investments.prices.last_error}</span>
              )}
              {investments.prices?.unresolved?.length > 0 && (
                <span className="valued-at">
                  Couldn't match a price for:{" "}
                  {investments.prices.unresolved.map((name) => (
                    <button key={name} className="link-btn"
                            onClick={() => onFixFund(name, null)}>
                      {name}
                    </button>
                  ))}
                </span>
              )}
            </p>
          )}
          {visibleHoldings.length > 0 && (
          <table className="value-table">
            <thead>
              <tr>
                <th>{activeTab.key === "Bonds" ? "Bond" : activeTab.key === "Stocks" ? "Stock" : "Fund or stock"}</th>
                <th className="right">Put in</th>
                <th className="right">Worth now</th>
                <th className="right">Gain</th>
                <th aria-label="Update" />
              </tr>
            </thead>
            <tbody>
              {visibleHoldings.map((h) => {
                const pct =
                  h.gain == null || !h.invested ? null : (h.gain / h.invested) * 100;
                return (
                  <tr key={`${h.type}-${h.instrument}`}>
                    <td data-label="Fund or stock">
                      {h.instrument}
                      <span className="valued-at">{h.type}</span>
                      {h.quantity != null && h.quantity > 0 && (
                        <span className="valued-at">
                          {h.quantity} held
                          {h.avg_price != null && ` · avg ${formatINRWhole(h.avg_price)}`}
                          {h.symbol && ` · ${h.symbol.replace(".NS", "")}`}
                          {h.price != null && ` · now ${formatINR(h.price)}`}
                        </span>
                      )}
                    </td>
                    <td className="right" data-label="Put in">
                      {formatINRWhole(h.invested)}
                    </td>
                    <td className="right" data-label="Worth now">
                      {h.value == null ? (
                        <span className="muted">not valued</span>
                      ) : (
                        <>
                          {formatINRWhole(h.value)}
                          {h.valued_at && (
                            <span className="valued-at">as of {formatDay(h.valued_at)}</span>
                          )}
                          {h.units != null && h.quantity == null && (
                            <span className="valued-at">
                              {h.units_exact ? "" : "≈ "}{h.units.toFixed(3)} units
                              {onFixFund && (
                                <>
                                  {" · "}
                                  <button className="link-btn"
                                          onClick={() => onFixFund(h.instrument, h.units_exact ? h.units : 0)}>
                                    set exact
                                  </button>
                                </>
                              )}
                            </span>
                          )}
                        </>
                      )}
                    </td>
                    <td
                      className={`right amount ${
                        h.gain == null ? "" : h.gain >= 0 ? "credit" : "debit"
                      }`}
                      data-label="Gain"
                    >
                      {h.gain == null ? (
                        <span className="muted">—</span>
                      ) : (
                        <>
                          {h.gain >= 0 ? "+" : "−"}
                          {formatINRWhole(Math.abs(h.gain))}
                          {pct != null && (
                            <span className="valued-at">
                              {h.gain >= 0 ? "+" : "−"}
                              {Math.abs(pct).toFixed(1)}%
                            </span>
                          )}
                        </>
                      )}
                    </td>
                    <td className="right">
                      {onValueInvestment && (
                        <button
                          className="link-btn"
                          onClick={() =>
                            onValueInvestment(h.type, h.value, h.invested, h.instrument)
                          }
                        >
                          {h.value == null ? "set value" : "update"}
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          )}
          <p className="chart-note">
            Put in is money currently placed, net of anything redeemed. Valuing a fund
            here overrides nothing above — a value set on the whole type wins, and
            otherwise the type adds up from these.
          </p>
        </ChartCard>
      )}

      {netWorth.length > 0 && (
        <ChartCard title="Net worth — bank, Splitwise and investments">
          <ResponsiveContainer width="100%" height={220}>
            <AreaChart data={netWorth}>
              <defs>
                <linearGradient id="netWorthFill" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="#a78bfa" stopOpacity={0.35} />
                  <stop offset="100%" stopColor="#a78bfa" stopOpacity={0} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="3 3" stroke="#2a2f3a" />
              {/* Four points a month, so only the month starts get a label —
                  otherwise a year of ticks collides into an unreadable smear. */}
              <XAxis
                dataKey="date"
                ticks={netWorth.filter((d) => d.date.endsWith("-01")).map((d) => d.date)}
                tickFormatter={(d) => formatMonth(d.slice(0, 7))}
                stroke="#7b8494"
                fontSize={12}
              />
              <YAxis stroke="#7b8494" fontSize={12} tickFormatter={formatINRWhole} width={70} />
              <Tooltip
                contentStyle={tooltipStyle}
                formatter={(v) => formatINRWhole(v)}
                labelFormatter={formatDay}
              />
              <Legend />
              <Area isAnimationActive={false} type="monotone" dataKey="net_worth"
                    name="Net worth" stroke="#a78bfa" fill="url(#netWorthFill)" strokeWidth={2} />
              <Line isAnimationActive={false} type="monotone" dataKey="bank" name="Bank"
                    stroke="#34d399" strokeWidth={1} dot={false} />
              <Line isAnimationActive={false} type="monotone" dataKey="investments"
                    name="Investments" stroke="#4f8cff" strokeWidth={1} dot={false} />
            </AreaChart>
          </ResponsiveContainer>
          <p className="chart-note">
            Unlike the Net balance card, this includes investments — it's what you own,
            not what you can spend today. Sampled on the 1st, 8th, 16th and 24th of each
            month, so it can trail the cards above by up to a week. Points before you
            first valued something count those investments at cost, so the line can step
            up when a real figure replaces the estimate.
          </p>
        </ChartCard>
      )}

      <ChartCard title="Savings rate — share of income not spent">
        <ResponsiveContainer width="100%" height={220}>
          <LineChart data={monthly.filter((m) => m.savings_rate !== null)}>
            <CartesianGrid strokeDasharray="3 3" stroke="#2a2f3a" />
            <XAxis dataKey="month" tickFormatter={formatMonth} stroke="#7b8494" fontSize={12} />
            <YAxis stroke="#7b8494" fontSize={12} unit="%" width={50} />
            <Tooltip contentStyle={tooltipStyle} formatter={(v) => `${v}%`}
                     labelFormatter={formatMonth} />
            <Line isAnimationActive={false} type="monotone" dataKey="savings_rate" name="Saved" stroke="#34d399"
                  strokeWidth={2} dot={{ r: 3 }} />
          </LineChart>
        </ResponsiveContainer>
        {/* Investing counts as saved here, unlike the Net card which treats it as
            money that left the account. Said plainly so the two don't look wrong. */}
        <p className="chart-note">Money invested counts as saved, not spent.</p>
      </ChartCard>

      {categoryTrends.data.length > 0 && (
        <ChartCard title="Category trends">
          <ResponsiveContainer width="100%" height={220}>
            <AreaChart data={categoryTrends.data}>
              <CartesianGrid strokeDasharray="3 3" stroke="#2a2f3a" />
              <XAxis dataKey="month" tickFormatter={formatMonth} stroke="#7b8494" fontSize={12} />
              <YAxis stroke="#7b8494" fontSize={12} tickFormatter={formatINRWhole} width={70} />
              <Tooltip contentStyle={tooltipStyle} formatter={(v) => formatINRWhole(v)}
                       labelFormatter={formatMonth} />
              <Legend wrapperStyle={{ fontSize: 11 }} />
              {categoryTrends.categories.map((category, i) => (
                <Area isAnimationActive={false} key={category} type="monotone" dataKey={category} name={category}
                      stackId="cat" stroke={PALETTE[i % PALETTE.length]}
                      fill={PALETTE[i % PALETTE.length]} fillOpacity={0.5} />
              ))}
            </AreaChart>
          </ResponsiveContainer>
        </ChartCard>
      )}
    </div>
  );
}
