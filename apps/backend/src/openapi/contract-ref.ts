/** Name of a model exported by @docqa/contracts. */
export type ContractName =
    | 'AnswerDeltaEvent'
    | 'ApiErrorResponse'
    | 'AskQuestionRequest'
    | 'CompleteUploadRequest'
    | 'CompleteUploadResponse'
    | 'CreateGroupRequest'
    | 'DevUser'
    | 'DocumentPage'
    | 'FeedbackResponse'
    | 'InfoResponse'
    | 'JobProgress'
    | 'LivenessResponse'
    | 'QueryAnswer'
    | 'QueryStartedEvent'
    | 'ReadinessResponse'
    | 'StartUploadRequest'
    | 'SubmitFeedbackRequest'
    | 'TenantGroup'
    | 'TenantGroupList'
    | 'TenantUser'
    | 'TenantUserList'
    | 'UpdateTenantUserRequest'
    | 'UploadPlan';

/**
 * Points a response at a model in @docqa/contracts. `make contracts` fills in
 * `components.schemas` from the TypeScript models, so they stay the single source of truth.
 */
export function contractRef(name: ContractName): { $ref: string } {
    return { $ref: `#/components/schemas/${name}` };
}
