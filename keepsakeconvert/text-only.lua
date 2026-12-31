-- Text formats cannot hold pictures or layout boxes, so keep only the words.
function Image() return {} end
function Figure(figure) return figure.content end
function Div(div) return div.content end
function Span(span) return span.content end
