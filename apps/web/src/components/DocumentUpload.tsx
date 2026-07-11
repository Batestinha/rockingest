import { Button, Card, Empty, List, Space, Tag, Typography, Upload, message } from "antd";
import type { UploadRequestOption } from "rc-upload/lib/interface";
import { FileUp, RefreshCw } from "lucide-react";
import type { JSX } from "react";
import { useCallback, useEffect, useState } from "react";
import { type SourceDocument, fetchDocuments, uploadDocument } from "../api/client";

const { Text } = Typography;

function latestRunStatus(document: SourceDocument): string {
  return document.ingestionRuns[0]?.status ?? "no run";
}

export function DocumentUpload(): JSX.Element {
  const [documents, setDocuments] = useState<SourceDocument[]>([]);
  const [loading, setLoading] = useState(false);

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
                  </Space>
                  <Text type="secondary" copyable>
                    {document.id}
                  </Text>
                  <Text type="secondary">SHA-256: {document.sha256}</Text>
                </Space>
              </Card>
            </List.Item>
          )}
        />
      )}
    </Space>
  );
}
