/** Name of a model exported by @docqa/contracts. */
export type ContractName =
    | 'AnswerDeltaEvent'
    | 'ApiErrorResponse'
    | 'AskQuestionRequest'
    | 'DevUser'
    | 'FeedbackResponse'
    | 'InfoResponse'
    | 'LivenessResponse'
    | 'QueryAnswer'
    | 'QueryStartedEvent'
    | 'ReadinessResponse'
    | 'SubmitFeedbackRequest';

/**
 * Points a response at a model in @docqa/contracts. `make contracts` fills in
 * `components.schemas` from the TypeScript models, so they stay the single source of truth.
 */
export function contractRef(name: ContractName): { $ref: string } {
    return { $ref: `#/components/schemas/${name}` };
}
