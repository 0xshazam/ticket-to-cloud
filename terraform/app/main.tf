# One app: its network and its VM.

locals {
  tags = {
    app    = var.app_name
    ticket = tostring(var.ticket_id)
    team   = var.team
  }
}

resource "azurerm_virtual_network" "app" {
  name                = "vnet-${var.app_name}"
  resource_group_name = var.resource_group_name
  location            = var.region
  address_space       = ["10.10.0.0/24"]
  tags                = local.tags
}

resource "azurerm_subnet" "app" {
  name                 = "snet-app"
  resource_group_name  = var.resource_group_name
  virtual_network_name = azurerm_virtual_network.app.name
  address_prefixes     = ["10.10.0.0/27"]
}

resource "azurerm_network_security_group" "app" {
  #checkov:skip=CKV_AZURE_160:The website must be open to everyone on port 80, the subject asks for an http address
  name                = "nsg-${var.app_name}"
  resource_group_name = var.resource_group_name
  location            = var.region
  tags                = local.tags

  security_rule {
    name                       = "http"
    priority                   = 100
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "Tcp"
    source_port_range          = "*"
    source_address_prefix      = "Internet"
    destination_port_range     = "80"
    destination_address_prefix = "*"
  }

  security_rule {
    name                       = "ssh-from-runner"
    priority                   = 110
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "Tcp"
    source_port_range          = "*"
    source_address_prefix      = "${var.runner_ip}/32"
    destination_port_range     = "22"
    destination_address_prefix = "*"
  }
}

resource "azurerm_subnet_network_security_group_association" "app" {
  subnet_id                 = azurerm_subnet.app.id
  network_security_group_id = azurerm_network_security_group.app.id
}

resource "azurerm_public_ip" "app" {
  name                = "pip-${var.app_name}"
  resource_group_name = var.resource_group_name
  location            = var.region
  allocation_method   = "Static"
  sku                 = "Standard"
  tags                = local.tags
}

resource "azurerm_network_interface" "app" {
  #checkov:skip=CKV_AZURE_119:The app needs a public address, the firewall only opens port 80 to everyone
  name                = "nic-${var.app_name}"
  resource_group_name = var.resource_group_name
  location            = var.region
  tags                = local.tags

  ip_configuration {
    name                          = "main"
    subnet_id                     = azurerm_subnet.app.id
    private_ip_address_allocation = "Dynamic"
    public_ip_address_id          = azurerm_public_ip.app.id
  }
}

resource "azurerm_linux_virtual_machine" "app" {
  name                  = "vm-${var.app_name}"
  resource_group_name   = var.resource_group_name
  location              = var.region
  size                  = "Standard_D2als_v6" # the only size allowed by the Azure policy
  disk_controller_type  = "NVMe"
  admin_username        = "boxbox"
  network_interface_ids = [azurerm_network_interface.app.id]
  tags                  = local.tags

  allow_extension_operations = false # nothing can be installed from the Azure side

  admin_ssh_key {
    username   = "boxbox"
    public_key = tls_private_key.app.public_key_openssh
  }

  os_disk {
    name                 = "disk-${var.app_name}"
    caching              = "ReadWrite"
    storage_account_type = "StandardSSD_LRS"
  }

  source_image_reference {
    publisher = "Canonical"
    offer     = "ubuntu-24_04-lts"
    sku       = "server"
    version   = "latest"
  }
}
