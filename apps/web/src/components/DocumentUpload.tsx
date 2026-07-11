import { Button, Card, Collapse, Empty, Image, List, Space, Tag, Typography, Upload, message } from "antd";
import type { UploadRequestOption } from "rc-upload/lib/interface";
import { FileUp, RefreshCw } from "lucide-react";
import type { JSX } from "react";
import { useCallback, useEffect, useState } from "react";
import { type SourceDocument, type SourcePage, fetchDocumentPages, fetchDocuments, uploadDocument } from "../api/client";

const { Text } = Typography;
const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:4100";

function latestRunStatus(document: SourceDocument): string {
  return document.ingestionRuns[0]?.status ?? "no run";
}

export function DocumentUpload(): JSX.Element {
  const [documents, setDocuments] = useState<SourceDocument[]>([]);
  const [selectedDocument, setSelectedDocument] = useState<SourceDocument | null>(null);
  const [pages, setPages] = useState<SourcePage[]>([]);
  const [loading, setLoading] = useState(false);
  const [pageLoading, setPageLoading] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setDocuments(await fetchDocuments());
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load documents");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const loadPages = async (document: SourceDocument) => {
    setSelectedDocument(document);
    setPageLoading(true);
    try {
      setPages(await fetchDocumentPages(document.id));
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load document pages");
    } finally {
      setPageLoading(false);
    }
  };

  const customRequest = async (options: UploadRequestOption) => {
    const file = options.file;
    if (!(file instanceof File)) {
      options.onError?.(new Error("Expected browser File upload"));
      return;
    }

    try {
      await uploadDocument(file);
      options.onSuccess?.({});
      message.success("Document queued for ingestion");
      await refresh();
    } catch (error) {
      options.onError?.(error instanceof Error ? error : new Error("Upload failed"));
    }
  };

  return (
    <Space direction="vertical" size="middle" className="full-width">
      <Card size="small">
        <Space wrap>
          <Upload customRequest={customRequest} showUploadList={false} accept=".pdf,image/*">
            <Button type="primary" icon={<FileUp size={16} />}>
              Upload guide
            </Button>
          </Upload>
          <Button icon={<RefreshCw size={16} />} onClick={refresh} loading={loading}>
            Refresh
          </Button>
        </Space>
      </Card>

      {documents.length === 0 ? (
        <Empty description="No guides uploaded yet" />
      ) : (
        <List
          loading={loading}
          dataSource={documents}
          renderItem={(document) => (
            <List.Item>
              <Card className="document-card" size="small">
                <Space direction="vertical" size="small" className="full-width">
                  <Space wrap>
                    <Text strong>{document.originalFilename}</Text>
                    <Tag>{document.mediaType}</Tag>
                    <Tag color="blue">{document.sourceRights}</Tag>
                    <Tag>{latestRunStatus(document)}</Tag>
                    <Tag>{document.pageCount} pages</Tag>
                    <Tag>{document.candidateCount} candidates</Tag>
                  </Space>
                  <Text type="secondary" copyable>
                    {document.id}
                  </Text>
                  <Text type="secondary">SHA-256: {document.sha256}</Text>
                  <Button size="small" onClick={() => void loadPages(document)}>
                    View pages
                  </Button>
                </Space>
              </Card>
            </List.Item>
          )}
        />
      )}

      {selectedDocument ? (
        <Card
          title={`Pages: ${selectedDocument.originalFilename}`}
          size="small"
          loading={pageLoading}
          className="document-card"
        >
          {pages.length === 0 ? (
            <Empty description="No extracted pages yet" />
          ) : (
            <Collapse
              items={pages.map((page) => ({
                key: page.id,
                label: (
                  <Space wrap>
                    <Text strong>Page {page.pageNumber}</Text>
                    <Tag>{page.artifact.parser ?? "unknown parser"}</Tag>
                    {page.artifact.mode ? <Tag>{page.artifact.mode}</Tag> : null}
                    {typeof page.artifact.confidence === "number" ? (
                      <Tag>{Math.round(page.artifact.confidence * 100)}% confidence</Tag>
                    ) : null}
                  </Space>
                ),
                children: (
                  <Space direction="vertical" className="full-width" size="small">
                    {page.imageUrl ? (
                      <Image
                        src={`${API_BASE_URL}${page.imageUrl}`}
                        alt={`Page ${page.pageNumber}`}
                        className="page-preview"
                      />
                    ) : null}
                    {page.artifact.warnings?.length ? (
                      <Text type="warning">{page.artifact.warnings.join(" ")}</Text>
                    ) : null}
                    <pre className="payload-preview">{page.textPreview || "No text extracted"}</pre>
                  </Space>
                )
              }))}
            />
          )}
        </Card>
      ) : null}
    </Space>
  );
}
