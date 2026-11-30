// Événements émis par la simulation du mode Gestionnaire (spec §9.2). Sans three.
export const MEV = Object.freeze({
  DAY_START: 'day:start',             // {day, month, year}
  MONTH_CLOSE: 'month:close',         // {month, ledger, kpis}
  INVOICES_ISSUED: 'invoices:issued', // {count, total}
  OUVRAGE_BROKEN: 'ouvrage:broken',   // {id, severity}
  OUVRAGE_STATE: 'ouvrage:state',     // {id, state}
  REPAIR_DONE: 'repair:done',         // {taskId, ouvrageId, hours}
  PAYMENT: 'payment',                 // {groupId, amount, via}
  GROUP_STATE: 'group:state',         // {groupId, state}
  DEPOSIT: 'deposit',                 // {unitId, amount}
  UNIT_ARRIVED: 'unit:arrived',       // {unitId, target}
  UNIT_IDLE: 'unit:idle',             // {unitId}
  TASK_NEW: 'task:new',               // {id}
  TASK_DONE: 'task:done',             // {id}
  CASH_LOW: 'cash:low',               // {cash}
  ROAD_CUT: 'road:cut',               // {edgeIds}
  ROAD_OPEN: 'road:open',             // {edgeIds}
  ADVICE: 'advice',                   // {id, text, cmd}
  OBJECTIVE: 'objective:progress',    // {key, value}
  SCENARIO_END: 'scenario:end',       // {}
  MESSAGE: 'message',                 // {text, level}
});
