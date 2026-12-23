/**
 * AiDraftDialog.jsx — Générer un schéma avec l'IA, le relire, puis le créer.
 *
 * Déroulement :
 *   1. l'utilisateur décrit sa base, puis "Generate" (api.draftSchema) ;
 *   2. le serveur renvoie un brouillon VÉRIFIÉ, affiché en aperçu ;
 *   3. "Accept and create" (api.applyDraft) crée le schéma.
 *      RIEN n'est écrit en base avant ce clic.
 *
 * Sécurité : tout texte venant de l'IA est affiché avec {texte} en JSX (React
 * l'échappe : "<script>" s'affiche comme du texte), jamais avec dangerouslySetInnerHTML.
 *
 * Coût : chaque génération est un appel payant. Un verrou (useRef) empêche les
 * doubles clics, et la fenêtre ne peut pas être fermée pendant un appel.
 */
import React, { useRef, useState } from "react";
import { api } from "../api";
import { RELATION_LABEL } from "../constants";
import { errorMessage } from "../session";

// Doit rester identique au serveur (MAX_DESCRIPTION_LENGTH dans backend/ai/draft.py)
const MAX_DESCRIPTION = 2000;

/** Message clair selon le code d'erreur du serveur ; sinon, errorMessage habituel. */
function aiErrorMessage(err, action) {
  // Délai dépassé : axios abandonne SANS réponse du serveur (errorMessage dirait "Cannot reach the server")
  if (err?.code === "ECONNABORTED" || err?.code === "ETIMEDOUT") {
    return "The AI took too long to answer. Please try again.";
  }
  const status = err?.response?.status;
  if (status === 503) {
    return "AI generation is not configured on this server. Ask the administrator to set it up.";
  }
  if (status === 502) {
    return "The AI service is temporarily unavailable. Please try again in a moment.";
  }
  if (status === 422) {
    return action === "apply"
      ? "The server rejected this draft. Nothing was saved. Try generating it again."
      : "The AI could not produce a valid schema. Try describing your database differently.";
  }
  return errorMessage(err, action === "apply" ? "Could not create the schema." : "Could not generate a schema.");
}

/** Type affiché d'un champ : VARCHAR(100), INTEGER… */
const fieldType = (f) => (f.length ? `${f.type}(${f.length})` : f.type);

/** Un champ du brouillon, avec les mêmes badges que FieldPanel (PK, NN, UQ, valeur par défaut). */
function DraftField({ field }) {
  return (
    <li className="ed-item-main">
      <span className="ed-field-name">{field.name}</span>
      <span className="ed-field-type">{fieldType(field)}</span>
      <span className="ed-badges">
        {field.is_primary_key && <span className="ed-badge ed-badge-pk" title="Primary key">PK</span>}
        {!field.is_primary_key && !field.is_nullable && <span className="ed-badge" title="NOT NULL">NN</span>}
        {field.is_unique && <span className="ed-badge" title="UNIQUE">UQ</span>}
        {field.default_value && (
          <span className="ed-badge ed-badge-default" title="Default value">
            = {field.default_value}
          </span>
        )}
      </span>
    </li>
  );
}

/** Aperçu du brouillon vérifié : nom, tables, relations, avertissements, SQL. */
function DraftPreview({ result }) {
  const { draft } = result;
  return (
    <>
      <div className="ed-row">
        <h4 className="ed-grow">{draft.name}</h4>
        <span className="ed-muted">
          {draft.tables.length} table(s) · generated in {result.attempts} attempt(s)
        </span>
      </div>

      <ul className="ed-list">
        {draft.tables.map((table) => (
          <li key={table.name} className="ed-item">
            <div className="ed-item-main">
              <span className="ed-field-name">{table.name}</span>
            </div>
            <ul className="ed-list">
              {table.fields.map((field) => (
                <DraftField key={field.name} field={field} />
              ))}
            </ul>
          </li>
        ))}
      </ul>

      <span className="ed-label">Relations</span>
      {draft.relations.length === 0 ? (
        <p className="ed-help">No relation.</p>
      ) : (
        <ul className="ed-relations">
          {draft.relations.map((r, i) => (
            <li key={i}>
              <span>
                {r.from_table}.{r.from_field}
              </span>
              <span className="ed-rel-arrow">→</span>
              <span>
                {r.to_table}.{r.to_field}
              </span>
              <span className="ed-rel-type">{RELATION_LABEL[r.type] || r.type}</span>
            </li>
          ))}
        </ul>
      )}

      {result.warnings.length > 0 && (
        <div className="ed-warnings">
          <strong>⚠ {result.warnings.length} warning(s)</strong>
          <ul>
            {result.warnings.map((w, i) => (
              <li key={i}>{w}</li>
            ))}
          </ul>
        </div>
      )}

      {/* <details> : bloc repliable natif du HTML, fermé par défaut */}
      <details>
        <summary className="ed-label">Verified SQL (SQLite)</summary>
        <pre className="ed-code">{result.sql}</pre>
      </details>
    </>
  );
}

export default function AiDraftDialog({ onClose, onCreated, notify }) {
  const [description, setDescription] = useState("");
  const [result, setResult] = useState(null); // réponse de api.draftSchema
  const [busy, setBusy] = useState(null); // null, "generating" ou "applying"

  // Verrou contre les doubles clics : modifié IMMÉDIATEMENT (contrairement à un état,
  // qui n'est mis à jour qu'au prochain affichage). Un 2e clic trop rapide ne passe pas.
  const lockRef = useRef(false);

  const generate = async () => {
    const text = description.trim();
    if (!text || lockRef.current) return;
    lockRef.current = true;
    setBusy("generating");
    setResult(null); // on n'accepte jamais un ancien brouillon par erreur
    try {
      setResult(await api.draftSchema(text));
    } catch (err) {
      notify("error", aiErrorMessage(err, "generate"));
    } finally {
      lockRef.current = false;
      setBusy(null);
    }
  };

  const accept = async () => {
    if (!result || lockRef.current) return;
    lockRef.current = true;
    setBusy("applying");
    try {
      const schema = await api.applyDraft(result.draft);
      // Succès : le parent ferme la fenêtre. Le verrou reste posé :
      // "Accept and create" ne peut plus être rappelé pour ce brouillon.
      onCreated(schema);
    } catch (err) {
      notify("error", aiErrorMessage(err, "apply"));
      lockRef.current = false;
      setBusy(null);
    }
  };

  // Pas de fermeture pendant un appel : il continuerait côté serveur (et serait facturé).
  const close = () => {
    if (!busy) onClose();
  };

  return (
    <div className="ed-modal-overlay" onClick={close}>
      <div className="ed-modal ed-modal-wide" onClick={(e) => e.stopPropagation()}>
        <div className="ed-row">
          <h3 className="ed-grow">Generate a schema with AI</h3>
        </div>

        <p className="ed-help">
          Describe the database you need. The AI proposes a draft, the server checks it, and nothing is saved until you
          click “Accept and create”.
        </p>

        <label className="ed-label" htmlFor="ai-description">
          Description
        </label>
        <textarea
          id="ai-description"
          className="small-input ed-full"
          rows={5}
          maxLength={MAX_DESCRIPTION}
          placeholder="e.g. A library with authors, books, members and loans."
          value={description}
          disabled={busy !== null}
          onChange={(e) => setDescription(e.target.value)}
        />
        <span className="ed-muted">
          {description.length} / {MAX_DESCRIPTION}
        </span>

        {busy === "generating" && <p className="ed-help">Generating… this can take up to a minute.</p>}
        {busy === "applying" && <p className="ed-help">Creating the schema…</p>}

        {result && <DraftPreview result={result} />}

        <div className="ed-row ed-actions">
          {result ? (
            <>
              <button className="chip primary" disabled={busy !== null} onClick={accept}>
                {busy === "applying" ? "Creating…" : "Accept and create"}
              </button>
              <button className="chip secondary" disabled={busy !== null || !description.trim()} onClick={generate}>
                Regenerate
              </button>
            </>
          ) : (
            <button className="chip primary" disabled={busy !== null || !description.trim()} onClick={generate}>
              {busy === "generating" ? "Generating…" : "Generate"}
            </button>
          )}
          <span className="ed-spacer" />
          <button className="chip secondary" disabled={busy !== null} onClick={close}>
            {result ? "Discard" : "Cancel"}
          </button>
        </div>
      </div>
    </div>
  );
}
