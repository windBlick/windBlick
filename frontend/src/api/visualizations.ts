import { VISUALIZATIONS_PATH, type VisualizationParameters, type VisualizationResponse } from '../types/contract'
import { postForm } from './client'

/**
 * POST /api/v0/visualizations (docs/api-contract.md §2, §7).
 *
 * Sends the original photo unchanged (EXIF preserved) plus the parameters
 * JSON as two multipart parts. Throws ApiProblem on error responses.
 */
export async function createVisualization(
  image: File,
  parameters: VisualizationParameters,
): Promise<VisualizationResponse> {
  const form = new FormData()
  form.append('image', image, image.name)
  form.append(
    'parameters',
    new Blob([JSON.stringify(parameters)], { type: 'application/json' }),
    'parameters.json',
  )
  return postForm<VisualizationResponse>(VISUALIZATIONS_PATH, form)
}

/** Data URL for displaying the rendered image from a response. */
export function resultImageUrl(res: VisualizationResponse): string {
  return `data:${res.image.mime_type || 'image/png'};base64,${res.image.data}`
}
