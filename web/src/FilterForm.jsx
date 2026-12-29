import { useState } from "react";

const EMPTY = { condition: "", drug: "", minAge: "", maxAge: "", gender: "", lab: "", op: ">", value: "", after: false };
const OPS = { ">": "above", ">=": "at or above", "<": "below", "<=": "at or below", "=": "equal to" };

/** The other way round, to change filters that were already set. */
function fromSpec({ condition = "", drug = "", gender = "", min_age_at_first_drug: minAge = "", max_age_at_first_drug: maxAge = "", lab }) {
  return { ...EMPTY, condition, drug, gender, minAge, maxAge, ...(lab && { lab: lab.code, op: lab.op, value: lab.value, after: lab.after_first_drug }) };
}

function toSpec(form) {
  const spec = {};
  if (form.condition) spec.condition = form.condition;
  if (form.gender) spec.gender = form.gender;
  if (form.drug) {
    spec.drug = form.drug;
    if (form.minAge !== "") spec.min_age_at_first_drug = Number(form.minAge);
    if (form.maxAge !== "") spec.max_age_at_first_drug = Number(form.maxAge);
  }
  if (form.lab) {
    spec.lab = { code: form.lab, op: form.op, value: Number(form.value), after_first_drug: Boolean(form.drug) && form.after };
  }
  return spec;
}

function Terms({ options }) {
  return options.map(({ code, label }) => <option key={code} value={code}>{label}</option>);
}

/** Counts without any AI, so it keeps working when the AI is down. */
export default function FilterForm({ terms, initial, busy, onCount }) {
  const [form, setForm] = useState(() => fromSpec(initial));
  const set = (name) => (event) => {
    const { type, checked, value } = event.target;
    setForm({ ...form, [name]: type === "checkbox" ? checked : value });
  };
  const spec = toSpec(form);
  const empty = Object.keys(spec).length === 0;

  return (
    <form className="filters" onSubmit={(event) => { event.preventDefault(); onCount(spec); }}>
      <label>Condition
        <select value={form.condition} onChange={set("condition")}><option value="">Any</option><Terms options={terms.condition} /></select>
      </label>
      <label>Gender
        <select value={form.gender} onChange={set("gender")}>
          <option value="">Any</option><option value="F">Female</option><option value="M">Male</option>
        </select>
      </label>
      <label>Drug taken
        <select value={form.drug} onChange={set("drug")}><option value="">Any</option><Terms options={terms.drug} /></select>
      </label>
      {form.drug && (
        <fieldset className="row">
          <legend>Age at first dose</legend>
          <label>From <input type="number" min="0" max="130" value={form.minAge} onChange={set("minAge")} /></label>
          <label>to <input type="number" min="0" max="130" value={form.maxAge} onChange={set("maxAge")} /></label>
        </fieldset>
      )}
      <label>Lab result
        <select value={form.lab} onChange={set("lab")}><option value="">Any</option><Terms options={terms.lab} /></select>
      </label>
      {form.lab && (
        <div className="row">
          <select aria-label="Compare the lab result" value={form.op} onChange={set("op")}>
            {Object.entries(OPS).map(([op, words]) => <option key={op} value={op}>{words}</option>)}
          </select>
          <input aria-label="Lab value" type="number" step="any" required value={form.value} onChange={set("value")} />
        </div>
      )}
      {form.lab && form.drug && (
        <label className="check">
          <input type="checkbox" checked={form.after} onChange={set("after")} /> Only results after the first dose
        </label>
      )}
      <div className="actions">
        <button disabled={busy || empty}>Count patients</button>
        {!empty && <button type="button" className="quiet" onClick={() => setForm(EMPTY)}>Clear filters</button>}
      </div>
    </form>
  );
}
