import React from 'react';
import { Anchor, Box, Divider, Group, Stack, Text, ThemeIcon, Title } from '@mantine/core';
import { BookOpen, Compass, Download, FolderOpen, ShieldCheck, Settings } from 'lucide-react';
import { ComicoreWordmark } from './wordmark';

const sections = [
  { icon: Compass, title: 'Discover', description: 'Browse recently listed single issues, view release details and add series to your collection.' },
  { icon: FolderOpen, title: 'Your library', description: 'Browse your comics by publisher or series. See recently added issues and keep track of collection progress.' },
  { icon: BookOpen, title: 'Read anywhere', description: 'Open your CBZ, CBR and PDF comics in the built-in reader on desktop or mobile.' },
  { icon: Download, title: 'Downloads', description: 'Track transfers, pause or resume where supported, and see completed issues filed into your library.' },
  { icon: ShieldCheck, title: 'Library health', description: 'Review library coverage and identify issues that need attention.' },
  { icon: Settings, title: 'Settings', description: 'Manage your local password, optional Comic Vine API key and download preferences.' },
];

export function About() {
  return (
    <Box component="main" className="library-shell" maw={820} mx="auto">
      <Stack gap="lg" py="md">
        <Box>
          <Group justify="space-between" wrap="nowrap" mb="md"><Box className="comicore-shell-brand" maw={200}><ComicoreWordmark /></Box></Group>
          <Title order={2} size="h3" mb="xs">Your comics, in one place.</Title>
          <Text c="dimmed">No overwhelming menus to get buried in. Comicore keeps discovering, organizing and reading your comics simple.</Text>
        </Box>
        <Divider />
        {sections.map(({ icon: Icon, title, description }) => (
          <Group key={title} align="flex-start" wrap="nowrap" gap="md">
            <ThemeIcon color="orange" variant="light" radius="sm" size={40}><Icon size={21} strokeWidth={1.8} /></ThemeIcon>
            <Stack gap={4}>
              <Text fw={600}>{title}</Text>
              <Text size="sm" c="dimmed">{description}</Text>
            </Stack>
          </Group>
        ))}
        <Divider />
        <Box>
          <Text fw={600} mb={6}>Credits</Text>
          <Text size="sm" c="dimmed">
            Primary discovery source: <Anchor href="https://getcomics.org/" target="_blank" rel="noreferrer" c="orange">GetComics</Anchor>. Built with <Anchor href="https://mantine.dev/" target="_blank" rel="noreferrer" c="orange">Mantine</Anchor>. Metadata from <Anchor href="https://comicvine.gamespot.com/" target="_blank" rel="noreferrer" c="orange">Comic Vine</Anchor> and <Anchor href="https://www.comics.org/" target="_blank" rel="noreferrer" c="orange">Grand Comics Database</Anchor> (bundled local index, <Anchor href="https://creativecommons.org/licenses/by-sa/4.0/" target="_blank" rel="noreferrer" c="orange">CC BY-SA 4.0</Anchor>).
          </Text>
          <Anchor href="https://github.com/ItsNoted/comics" target="_blank" rel="noreferrer" size="sm" c="orange">GitHub repository</Anchor>
        </Box>
      </Stack>
    </Box>
  );
}
