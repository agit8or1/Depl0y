// FastAPI reports invalid input as a list of { loc, msg }; everything else is text.
export function detailText (detail) {
  if (Array.isArray(detail)) {
    return detail.map(e => {
      const field = e?.loc?.slice(1).join('.')
      return field ? `${field}: ${e.msg}` : (e?.msg || String(e))
    }).join('; ')
  }
  return typeof detail === 'string' ? detail : ''
}

export function errorText (error, fallback) {
  return detailText(error?.response?.data?.detail) || fallback
}
