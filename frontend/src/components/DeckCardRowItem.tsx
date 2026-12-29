import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Popover, Space, Spin, Tag, Typography } from 'antd';
import type { DeckCardRow } from '../types';
import { getCardRenderUrls, getCardTileUrls } from '../utils/hearthstoneArt';

const { Text } = Typography;

export function rarityTagColor(rarity: string): string {
  const r = (rarity || '').toUpperCase();
  if (r === 'LEGENDARY') return 'gold';
  if (r === 'EPIC') return 'purple';
  if (r === 'RARE') return 'blue';
  return 'default';
}

export function rarityZh(rarity: string): string {
  const r = (rarity || '').toUpperCase();
  if (r === 'LEGENDARY') return '传说';
  if (r === 'EPIC') return '史诗';
  if (r === 'RARE') return '稀有';
  if (r === 'COMMON') return '普通';
  if (r === 'FREE') return '基本';
  return '';
}

interface CardFullPreviewProps {
  card: DeckCardRow;
  isSideboard?: boolean;
}

const CardFullPreview: React.FC<CardFullPreviewProps> = ({ card, isSideboard }) => {
  const renderUrls = useMemo(() => getCardRenderUrls(card.id), [card.id]);
  const [urlIndex, setUrlIndex] = useState(0);
  const [loaded, setLoaded] = useState(false);
  const imgRef = useRef<HTMLImageElement | null>(null);

  useEffect(() => {
    setUrlIndex(0);
    setLoaded(false);
  }, [card.id]);

  const currentUrl = urlIndex < renderUrls.length ? renderUrls[urlIndex] : null;

  useEffect(() => {
    const img = imgRef.current;
    if (img && img.complete && img.naturalWidth > 0) {
      setLoaded(true);
    }
  }, [currentUrl]);
  const rZh = rarityZh(card.rarity);

  if (!currentUrl) {
    return (
      <div className="hs-card-preview-fallback">
        <div className="hs-card-preview-fallback-head">
          <span
            className="hs-mana-crystal"
            style={isSideboard ? { background: 'var(--hs-emerald)' } : undefined}
          >
            {card.cost}
          </span>
          <Text strong style={{ fontSize: 14 }}>
            {card.name}
          </Text>
        </div>
        <Space size={6} wrap>
          {rZh && (
            <Tag bordered={false} color={rarityTagColor(card.rarity)} style={{ margin: 0 }}>
              {rZh}
            </Tag>
          )}
          <Tag bordered={false} style={{ margin: 0, fontFamily: 'var(--hs-font-mono)' }}>
            {card.id}
          </Tag>
        </Space>
        <Text type="secondary" style={{ fontSize: 12 }}>
          暂无在线卡面原图（离线或未收录）
        </Text>
      </div>
    );
  }

  return (
    <div className={`hs-card-preview-stage ${loaded ? 'is-loaded' : 'is-loading'}`}>
      {!loaded && (
        <div className="hs-card-preview-placeholder">
          <span
            className="hs-mana-crystal"
            style={isSideboard ? { background: 'var(--hs-emerald)' } : undefined}
          >
            {card.cost}
          </span>
          <Text strong style={{ fontSize: 13.5, textAlign: 'center' }}>
            {card.name}
          </Text>
          {rZh && (
            <Tag bordered={false} color={rarityTagColor(card.rarity)} style={{ margin: 0 }}>
              {rZh}
            </Tag>
          )}
          <Space size={6} style={{ marginTop: 6 }}>
            <Spin size="small" />
            <Text type="secondary" style={{ fontSize: 12 }}>
              加载卡面中…
            </Text>
          </Space>
        </div>
      )}
      <img
        ref={imgRef}
        key={currentUrl}
        src={currentUrl}
        alt={card.name}
        className={`hs-card-preview-img ${loaded ? 'is-loaded' : ''}`}
        decoding="async"
        referrerPolicy="no-referrer"
        onLoad={() => setLoaded(true)}
        onError={() => {
          setLoaded(false);
          setUrlIndex((prev) => prev + 1);
        }}
      />
    </div>
  );
};

interface DeckCardRowItemProps {
  card: DeckCardRow;
  isSideboard?: boolean;
  badgeText?: string;
}

export const DeckCardRowItem: React.FC<DeckCardRowItemProps> = ({
  card,
  isSideboard = false,
  badgeText,
}) => {
  const tileUrls = useMemo(() => getCardTileUrls(card.id), [card.id]);
  const [tileIndex, setTileIndex] = useState(0);
  const [tileLoaded, setTileLoaded] = useState(false);

  useEffect(() => {
    setTileIndex(0);
    setTileLoaded(false);
  }, [card.id]);

  const tileUrl = tileIndex < tileUrls.length ? tileUrls[tileIndex] : null;
  const rZh = rarityZh(card.rarity);
  const isLegendary = (card.rarity || '').toUpperCase() === 'LEGENDARY';

  return (
    <Popover
      trigger="hover"
      placement="right"
      arrow={false}
      zIndex={2000}
      mouseEnterDelay={0.12}
      mouseLeaveDelay={0.05}
      classNames={{ root: 'hs-card-preview-popover' }}
      styles={{
        body: {
          background: 'transparent',
          boxShadow: 'none',
          padding: 0,
        },
      }}
      content={<CardFullPreview card={card} isSideboard={isSideboard} />}
    >
      <div
        className={`hs-deck-card-row ${tileUrl && tileLoaded ? 'has-tile-art' : ''} ${
          isLegendary ? 'is-legendary' : ''
        }`}
      >
        {tileUrl && (
          <div className="hs-deck-card-tile-wrap" aria-hidden="true">
            <img
              key={tileUrl}
              src={tileUrl}
              alt=""
              className={`hs-deck-card-tile-img ${tileLoaded ? 'is-loaded' : ''}`}
              loading="lazy"
              decoding="async"
              referrerPolicy="no-referrer"
              onLoad={() => setTileLoaded(true)}
              onError={() => {
                setTileLoaded(false);
                setTileIndex((prev) => prev + 1);
              }}
            />
          </div>
        )}

        <Space size={8} className="hs-deck-card-meta">
          <span
            className="hs-mana-crystal"
            style={isSideboard ? { background: 'var(--hs-emerald)' } : undefined}
          >
            {card.cost}
          </span>
          <Text strong={!isSideboard} className="hs-deck-card-name">
            {card.name}
          </Text>
          {!isSideboard && rZh && (
            <Tag
              bordered={false}
              color={rarityTagColor(card.rarity)}
              className="hs-deck-card-rarity"
            >
              {rZh}
            </Tag>
          )}
          {badgeText && (
            <Tag
              bordered={false}
              color="warning"
              className="hs-deck-card-rarity"
            >
              {badgeText}
            </Tag>
          )}
          {isSideboard && card.owner_name && (
            <Text type="secondary" style={{ fontSize: 11.5 }}>
              ({card.owner_name})
            </Text>
          )}
        </Space>

        <span
          className={`hs-deck-card-count ${
            !isSideboard && card.count >= 2 ? 'is-multi' : ''
          }`}
        >
          ×{card.count}
        </span>
      </div>
    </Popover>
  );
};
