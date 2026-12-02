"""Emparejamiento del nombre leido en un vale con un cliente de cuenta corriente.

Ademas de comparar contra el nombre del cliente, aprende del historial de vales ya
cargados: cada vale guarda como lo leyo el OCR (``client_raw``) y con que cliente
quedo despues de revisarlo. Eso resuelve los casos que el parecido de letras no
puede: "Naty" o "Dani" son nombres de varios clientes, pero en la practica casi
siempre son la misma persona.

Orden de las evidencias:
1. Historial exacto: el mismo texto ya se asigno antes. Si casi siempre fue al mismo
   cliente, se asigna solo.
2. Historial parecido: el texto se parece a como se escribio antes el nombre de un
   cliente (variantes de letra manuscrita y errores de OCR).
3. Nombre del cliente y alias aprendidos (``vales_services.suggest_clients``).
La frecuencia con que cada cliente usa vales desempata entre candidatos parecidos.
"""

import math
from collections import Counter, defaultdict
from difflib import SequenceMatcher

from .models import AccountClient, AccountClientAlias, ValeImportItem
from .text_utils import normalize_name_shape, normalize_search_text

# Umbrales calibrados con el historial real (ver statsapp/management/commands/evaluate_vale_matching.py).
HISTORY_AUTO_SHARE = 0.75
FUZZY_HISTORY_MIN = 0.78


def _tokens(normalized):
    return [token for token in normalized.split() if len(token) >= 2]


class MatchMemory:
    """Lo aprendido de los vales ya cargados (texto leido -> cliente)."""

    def __init__(self):
        self.raw_clients = defaultdict(Counter)
        self.client_uses = Counter()
        self.client_raws = defaultdict(Counter)
        self._raw_index = {}

    @classmethod
    def load(cls):
        memory = cls()
        rows = (
            ValeImportItem.objects
            .filter(client__isnull=False)
            .exclude(client_raw='')
            .values_list('client_raw', 'client_id')
        )
        for raw, client_id in rows.iterator(chunk_size=2000):
            memory.add(raw, client_id)
        # Alias confirmados a mano cuentan como historial (con sus usos).
        for normalized, client_id, uses in AccountClientAlias.objects.values_list(
            'normalized_alias', 'client_id', 'uses',
        ):
            if normalized and not memory.raw_clients.get(normalized):
                memory.raw_clients[normalized][str(client_id)] += max(int(uses or 0), 1)
                memory._index(normalized)
        return memory

    def add(self, raw, client_id):
        normalized = normalize_search_text(raw)
        if not normalized or not client_id:
            return
        client_id = str(client_id)
        self.raw_clients[normalized][client_id] += 1
        self.client_uses[client_id] += 1
        self.client_raws[client_id][' '.join(str(raw).split())[:40]] += 1
        self._index(normalized)

    def _index(self, normalized):
        if normalized not in self._raw_index:
            self._raw_index[normalized] = (_tokens(normalized), normalize_name_shape(normalized))

    def exact(self, normalized):
        return self.raw_clients.get(normalized) or Counter()

    def similar_raws(self, normalized, minimum=FUZZY_HISTORY_MIN):
        """Textos ya vistos parecidos al leido, con su similitud."""
        tokens = _tokens(normalized)
        shape = normalize_name_shape(normalized)
        if not tokens:
            return []
        found = []
        for other, (other_tokens, other_shape) in self._raw_index.items():
            if other == normalized or not other_tokens:
                continue
            # Filtro barato antes de la comparacion completa.
            if SequenceMatcher(None, normalized, other).quick_ratio() < 0.55 and (
                not shape or not other_shape or SequenceMatcher(None, shape, other_shape).quick_ratio() < 0.6
            ):
                continue
            score = raw_similarity(tokens, other_tokens, normalized, other, shape, other_shape)
            if score >= minimum:
                found.append((other, score))
        return found

    def usage_prior(self, client_id):
        """0..1 segun cuantos vales tiene el cliente (desempate entre parecidos)."""
        uses = self.client_uses.get(str(client_id), 0)
        if not uses:
            return 0.0
        return min(1.0, math.log1p(uses) / math.log1p(200))


def raw_similarity(tokens, other_tokens, normalized, other, shape='', other_shape=''):
    """Parecido entre dos textos de nombre (token por token, tolerante a OCR)."""
    from .vales_services import _single_token_similarity

    if normalized == other:
        return 1.0
    remaining = list(other_tokens)
    scores = []
    for token in tokens:
        best_idx, best = -1, 0.0
        for idx, candidate in enumerate(remaining):
            score = _single_token_similarity(token, candidate)
            if score > best:
                best_idx, best = idx, score
        if best_idx >= 0:
            remaining.pop(best_idx)
        scores.append(best)
    token_score = sum(scores) / len(scores) if scores else 0.0
    # Tokens del otro texto sin pareja (p. ej. leyo solo el nombre y no el apellido).
    missing = len(remaining) / max(len(other_tokens), 1)
    token_score *= 1 - 0.12 * missing
    whole = SequenceMatcher(None, normalized, other).ratio()
    shape_score = SequenceMatcher(None, shape, other_shape).ratio() * 0.97 if shape and other_shape else 0.0
    return min(max(token_score, whole, shape_score), 0.99)


def _client_payload(client):
    from .vales_services import client_payload

    return client_payload(client)


def build_ocr_client_hints(memory, limit=150):
    """Lista de clientes frecuentes para que el OCR elija entre nombres que existen.

    Devuelve el texto para el prompt y el mapa codigo -> id de cliente. Cada cliente va
    con las formas en que mas se lo escribio en las hojas.
    """
    top_ids = [client_id for client_id, _ in memory.client_uses.most_common(limit)]
    if not top_ids:
        return {'text': '', 'codes': {}}
    clients = {str(client.id): client for client in AccountClient.objects.filter(pk__in=top_ids)}
    lines, codes = [], {}
    for client_id in top_ids:
        client = clients.get(client_id)
        if client is None:
            continue
        code = f'C{len(codes) + 1}'
        codes[code] = client_id
        written = [raw for raw, _ in memory.client_raws.get(client_id, Counter()).most_common(3)]
        suffix = f' (se escribe: {"; ".join(written)})' if written else ''
        lines.append(f'{code}: {client.full_name}{suffix}')
    return {'text': '\n'.join(lines), 'codes': codes}


def rank_clients(raw_name, memory, limit=4, ai_client_id=None):
    """Candidatos ordenados: [{'client_id', 'similitud', 'motivo', 'evidencia', 'ia'}].

    ``ai_client_id`` es el cliente que eligio el OCR de la lista de frecuentes. Solo suma
    cuando coincide con otra evidencia; por si solo queda como sugerencia.
    """
    from .vales_services import suggest_clients

    normalized = normalize_search_text(raw_name)
    if not normalized:
        return []
    candidates = {}

    def offer(client_id, score, motivo, evidence=''):
        client_id = str(client_id)
        current = candidates.get(client_id)
        if current is None or score > current['similitud']:
            candidates[client_id] = {
                'client_id': client_id,
                'similitud': round(min(score, 0.995), 4),
                'motivo': motivo,
                'evidencia': evidence,
                'ia': False,
            }

    # 1. El mismo texto ya se asigno antes.
    exact = memory.exact(normalized)
    total = sum(exact.values())
    for client_id, count in exact.items():
        share = count / total
        score = 0.9 + 0.09 * share if share >= 0.5 else 0.55 + 0.4 * share
        offer(client_id, score, 'historial', f'{count} de {total} vales con "{raw_name.strip()}"')

    # 2. Textos parecidos ya asignados (variantes de letra y de OCR).
    for other, similarity in memory.similar_raws(normalized):
        counts = memory.exact(other)
        other_total = sum(counts.values())
        for client_id, count in counts.items():
            share = count / other_total
            score = similarity * (0.88 + 0.1 * share)
            offer(client_id, score, 'historial_similar', f'parecido a "{other}" ({count} vales)')

    # 3. Nombre del cliente y alias.
    for item in suggest_clients(raw_name, limit=max(limit, 8)):
        client_id = (item.get('cliente') or {}).get('id')
        if client_id:
            offer(client_id, float(item.get('similitud') or 0), item.get('motivo') or 'similar')

    # 4. Lo que eligio la IA al leer la foto.
    if ai_client_id:
        ai_client_id = str(ai_client_id)
        if ai_client_id in candidates:
            entry = candidates[ai_client_id]
            entry['ia'] = True
            entry['similitud'] = round(min(entry['similitud'] + 0.04, 0.995), 4)
            entry['evidencia'] = (entry['evidencia'] + '; ' if entry['evidencia'] else '') + 'la IA leyo este cliente'
        else:
            offer(ai_client_id, 0.8, 'ia', 'la IA leyo este cliente en la foto')
            candidates[ai_client_id]['ia'] = True

    ranked = sorted(
        candidates.values(),
        key=lambda item: (-(item['similitud'] + 0.03 * memory.usage_prior(item['client_id'])), item['client_id']),
    )
    # Si el mismo texto casi siempre fue un cliente pero otro quedo primero (homonimo con
    # nombre exacto), el historial acierta mucho mas: va primero, pero se revisa a mano.
    if total and ranked:
        history_client, count = exact.most_common(1)[0]
        if count / total >= HISTORY_AUTO_SHARE and ranked[0]['client_id'] != history_client:
            entry = candidates[history_client]
            entry['similitud'] = round(min(max(entry['similitud'], ranked[0]['similitud']), 0.995), 4)
            entry['conflicto'] = True
            ranked = [entry] + [item for item in ranked if item['client_id'] != history_client]
    return ranked[:limit]


def should_auto_assign(ranked, raw_name, memory):
    """Asigna solo cuando la evidencia es clara; si no, queda para revisar.

    Reglas calibradas con 5.099 vales reales (evaluate_vale_matching): el historial del
    mismo texto manda; sin historial, cada tipo de parecido exige su propio margen.
    """
    if not ranked:
        return False
    best = ranked[0]
    second = ranked[1]['similitud'] if len(ranked) > 1 else 0.0
    gap = best['similitud'] - second
    normalized = normalize_search_text(raw_name)
    exact = memory.exact(normalized)
    total = sum(exact.values())
    if total:
        history_client, count = exact.most_common(1)[0]
        share = count / total
        if share >= HISTORY_AUTO_SHARE:
            # El mismo texto casi siempre fue este cliente: manda aunque haya homonimos,
            # salvo que otro cliente tenga un nombre todavia mas parecido (conflicto).
            return best['client_id'] == history_client and not best.get('conflicto')
        if share >= 0.5 and best['client_id'] != history_client:
            return False

    # La IA solo decide junto con otra evidencia; si eligio a otro, se revisa.
    if any(item['ia'] for item in ranked[1:]) and not best['ia']:
        return False
    if best['ia'] and best['motivo'] != 'ia' and best['similitud'] >= 0.9 and gap >= 0.03:
        return True

    single_token = len(_tokens(normalized)) == 1
    motivo, score = best['motivo'], best['similitud']
    if motivo == 'exacto':
        return gap >= 0.08
    if motivo in ('aprendido', 'apellido'):
        return score >= 0.9 and gap >= 0.03
    if motivo == 'historial_similar':
        return not single_token and score >= 0.9 and gap >= 0.08
    if motivo == 'manuscrito':
        return not single_token and score >= 0.9 and gap >= 0.03
    if motivo == 'prefijo':
        return single_token and score >= 0.9 and gap >= 0.08
    return False


def match_client(raw_name, memory=None, limit=4, ai_client_id=None):
    """Resultado para el OCR: cliente asignado (o None) y sugerencias para revisar."""
    memory = memory or MatchMemory.load()
    ranked = rank_clients(raw_name, memory, limit=limit, ai_client_id=ai_client_id)
    if not ranked:
        return {'client': None, 'suggestions': [], 'auto': False, 'match': None}
    clients = {
        str(client.id): client
        for client in AccountClient.objects.filter(pk__in=[item['client_id'] for item in ranked])
    }
    suggestions = []
    for item in ranked:
        client = clients.get(item['client_id'])
        if client is None:
            continue
        suggestions.append({
            'cliente': _client_payload(client),
            'similitud': item['similitud'],
            'motivo': item['motivo'],
            'evidencia': item['evidencia'],
        })
    if not suggestions:
        return {'client': None, 'suggestions': [], 'auto': False, 'match': None}
    auto = should_auto_assign(ranked, raw_name, memory) and ranked[0]['client_id'] in clients
    client = clients.get(ranked[0]['client_id']) if auto else None
    return {'client': client, 'suggestions': suggestions, 'auto': bool(client), 'match': suggestions[0]}
